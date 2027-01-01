"""Whose `.env` a command or a server may read: the operator's folder, or none."""

from __future__ import annotations

import ast
import json
import os
import plistlib
import shutil
import subprocess
import sys
import types
from functools import partial
from pathlib import Path, PurePosixPath

import pytest

import evermatter
from evermatter import dotenv_guard, env_compat, folder_settings, remote_setup_wizard

PACKAGE = Path(evermatter.__file__).parent
SETTING = "EVERMATTER_FOLDER_ENV"
REPO = Path(__file__).resolve().parents[1]


def _env_file(folder: Path, *lines: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".env").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return folder / ".env"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """Another project's folder, with a home that holds no installed service."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv(SETTING, raising=False)
    monkeypatch.setattr(folder_settings, "_reported", {})
    path = tmp_path / "project"
    path.mkdir()
    monkeypatch.chdir(path)
    return path


# ---- whose folder it is ------------------------------------------------------------------------------------------- #


def test_the_folder_is_the_operators_only_when_the_running_package_was_loaded_from_it(folder, monkeypatch):
    checkout = folder.parent / "checkout"
    for root in (checkout, folder):
        (root / "src" / "evermatter").mkdir(parents=True)
        (root / "pyproject.toml").write_text('[project]\nname = "evermatter"\n', encoding="utf-8")
    monkeypatch.setattr(folder_settings, "__file__", str(checkout / "src" / "evermatter" / "folder_settings.py"))
    assert folder_settings.is_used(checkout)
    assert not folder_settings.is_used(folder)  # a clone of the same project
    monkeypatch.setattr(folder_settings, "__file__", str(folder / "lib" / "evermatter" / "folder_settings.py"))
    assert not folder_settings.is_used(folder)


def _unit(home: Path, text: str, name: str = "evermatter") -> Path:
    path = home / ".config" / "systemd" / "user" / f"{name}.service"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX service definitions")
@pytest.mark.parametrize("value, used", [
    ("{}", True), ("/elsewhere\nWorkingDirectory={}", True), ("{}\nWorkingDirectory=/elsewhere", False),
    ("/elsewhere", False), ("%h/project", False), ("~", False), ("project", False), ("", False),
])
def test_the_folder_that_the_systemd_unit_records_is_the_operators(value, used, folder, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert not folder_settings.is_used(folder)
    _unit(folder.parent / "home", f"[Service]\nWorkingDirectory={value.format(folder)}\n")
    assert folder_settings.is_used(folder) is used


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX service definitions")
def test_a_unit_path_reads_as_the_installer_writes_it(folder, monkeypatch):
    from evermatter import install_names

    monkeypatch.setattr(sys, "platform", "linux")
    odd = folder.parent / "a folder\\with\tsigns"
    odd.mkdir()
    _unit(folder.parent / "home", f"[Service]\nWorkingDirectory={install_names._scalar_path(str(odd))}\n")
    assert folder_settings.is_used(odd) and not folder_settings.is_used(folder)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX service definitions")
def test_a_service_record_inside_the_folder_proves_nothing(folder, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(folder / "config"))
    unit = folder / "config" / "systemd" / "user" / "evermatter.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(f"[Service]\nWorkingDirectory={folder}\n", encoding="utf-8")
    assert not folder_settings.is_used(folder)
    monkeypatch.delenv("XDG_CONFIG_HOME")
    linked = folder.parent / "home" / ".config" / "systemd" / "user" / "evermatter.service"
    linked.parent.mkdir(parents=True)
    linked.symlink_to(unit)
    assert not folder_settings.is_used(folder)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX service definitions")
def test_the_folder_that_the_launch_agent_records_is_the_operators(folder, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    agent = folder.parent / "home" / "Library" / "LaunchAgents" / "com.evermatter.plist"
    agent.parent.mkdir(parents=True)
    agent.write_bytes(plistlib.dumps({"WorkingDirectory": str(folder)}))
    assert folder_settings.is_used(folder) and not folder_settings.is_used(folder.parent)
    agent.write_bytes(b"damaged")
    assert not folder_settings.is_used(folder)


def test_the_folder_that_the_windows_service_records_is_the_operators(folder, monkeypatch):
    held = {}

    class Key:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    def open_key(_root, name):
        if name not in held:
            raise FileNotFoundError(name)
        return Key(name)

    registry = types.SimpleNamespace(
        HKEY_LOCAL_MACHINE=object(), OpenKey=open_key, QueryValueEx=lambda key, value: (held[key.name][value], 2))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(sys, "platform", "win32")
    assert not folder_settings.is_used(folder)
    key = r"SYSTEM\CurrentControlSet\Services\exomem\Parameters"
    held[key] = {"AppDirectory": str(folder)}
    assert folder_settings.is_used(folder)
    held[key] = {"AppDirectory": r"%SystemDrive%\service"}
    assert not folder_settings.is_used(folder)


def test_the_caller_asks_for_one_folder_by_its_full_path_and_no_file_can(folder, monkeypatch):
    for value, used in ((str(folder), True), (".", False), ("1", False), (str(folder.parent), False)):
        monkeypatch.setenv(SETTING, value)
        assert folder_settings.is_used(folder) is used, value
    monkeypatch.delenv(SETTING)
    for name in (SETTING, "EXOMEM_FOLDER_ENV", "KB_MCP_FOLDER_ENV"):
        path = _env_file(folder, f"{name}={folder}", "EVERMATTER_PROBE=1")
        assert env_compat.dotenv_settings(path)[0] == {"EVERMATTER_PROBE": "1"}


# ---- what is said -------------------------------------------------------------------------------------------------- #


def test_an_unused_file_is_named_once_and_only_when_it_holds_a_setting(folder, monkeypatch, capsys):
    read = partial(dotenv_guard.working_directory_dotenv, takes=folder_settings.SERVER_TAKES)
    _env_file(folder, "PYTHONPATH=/x", "DATABASE_URL=synthetic")
    assert read() is None
    assert capsys.readouterr().err == ""
    for line in ("EXOMEM_LOG_DIR=/synthetic-value", "fastmcp_home=/synthetic-value", "KB_MCP_HOST=${MISSING}"):
        monkeypatch.setattr(folder_settings, "_reported", {})
        _env_file(folder, line)
        assert dotenv_guard.working_directory_dotenv() is None
        assert capsys.readouterr().err == ""  # a reader that takes none of its settings
        for _ in range(2):
            assert read() is None
        said = capsys.readouterr().err
        assert said.count(str(folder / ".env")) == 1 and f"set {SETTING} to {folder}" in said, said
        assert "synthetic-value" not in said
    monkeypatch.setenv(SETTING, str(folder))
    assert read() == folder / ".env"
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("in_use", [False, True], ids=["no vault in use", "another vault in use"])
def test_a_place_in_use_is_named_only_when_there_is_one(in_use, folder, monkeypatch):
    for name in env_compat.names_for("EVERMATTER_VAULT_PATH"):
        monkeypatch.delenv(name, raising=False)
    if in_use:
        monkeypatch.setenv("EXOMEM_VAULT_PATH", str(folder.parent / "vault"))
    said = folder_settings.notice(_env_file(folder, f"EVERMATTER_VAULT_PATH={folder.parent / 'other'}"))
    assert ("in use" in said) is in_use, said
    assert ("EVERMATTER_VAULT_PATH, which is not set here" in said) is not in_use, said
    # A line that needs a name of the environment is unknown, not another place.
    said = folder_settings.notice(_env_file(folder, "EVERMATTER_VAULT_PATH=${SYNTHETIC_NAME}"))
    assert "Its EVERMATTER_VAULT_PATH line needs a name from the environment" in said and "in use" not in said, said


@pytest.mark.skipif(sys.platform == "win32", reason="Windows names hold no control characters")
def test_a_message_about_a_written_file_escapes_its_path(folder, vault):
    """The refusal inside a vault and the row of the written file."""
    odd = "a\x1b[2Jb"
    for place, answers in ((vault / odd, {}), (folder / odd, {"base_url": "https://memory.example"})):
        place.mkdir()
        said = []
        remote_setup_wizard.run_remote_setup(
            vault=str(vault), tunnel="ngrok", github_client_id="synthetic-id", github_client_secret="synthetic-client",
            github_username="example-owner", github_user_id="7", yes=True, probe=False, env_path=place / ".env",
            print_fn=said.append, doctor_fn=lambda **_: types.SimpleNamespace(success=True), load_env_fn=lambda _: None, **answers)
        text = "\n".join(said)
        assert r"a\x1b[2Jb" in text and "\x1b" not in text, text


@pytest.mark.parametrize("asked", [False, True], ids=["a foreign folder", "the folder is asked for"])
def test_a_relative_fastmcp_file_is_a_choice_only_in_a_folder_that_counts(asked, start, folder, tmp_path):
    (folder / "other.env").write_text(f"FASTMCP_HOME={tmp_path / 'chosen'}\n", encoding="utf-8")
    exported = {SETTING: str(folder)} if asked else {}
    result = start("--transport", "stdio", FASTMCP_ENV_FILE="other.env", **exported)
    assert (result.home == str(tmp_path / "chosen")) is asked, result.err[-3000:]


@pytest.mark.parametrize("line, doctor, setup", [
    ("FASTMCP_HOME=/x", False, False), ("EVERMATTER_LOG_DIR=/x", True, False), ("KB_MCP_BASE_URL=https://x.example", True, True),
])
def test_a_process_names_the_file_only_for_a_setting_that_it_would_take(line, doctor, setup, folder, monkeypatch, capsys):
    from evermatter import setup_wizard

    _env_file(folder, line)
    assert (folder_settings.current_notice() is not None) is doctor
    assert setup_wizard._configured_mcp_url(mcp_url=None, force_stdio=False, cwd=folder, environ={}) is None
    assert (str(folder / ".env") in capsys.readouterr().err) is setup


@pytest.mark.parametrize("system, name, line", [
    ("posix", "a folder's", "export EVERMATTER_FOLDER_ENV='{}/a folder'\"'\"'s'"), ("posix", "plain", "export EVERMATTER_FOLDER_ENV={}/plain"),
    ("nt", "a\u0027b\u2018c\u2019d\u201ae\u201bf",
     "$env:EVERMATTER_FOLDER_ENV = '{}/a\u0027\u0027b\u2018\u2018c\u2019\u2019d\u201a\u201ae\u201b\u201bf'"),
    ("nt", "a \u201cfolder\u201d", "$env:EVERMATTER_FOLDER_ENV = '{}/a \u201cfolder\u201d'"),
    ("posix", "a & b^c%d", "export EVERMATTER_FOLDER_ENV='{}/a & b^c%d'"), ("posix", "a\\b", None),
    ("nt", "a\\b", "$env:EVERMATTER_FOLDER_ENV = '{}/a\\b'"), ("nt", "a&b", None), ("nt", "a^b", None), ("nt", "a%b", None),
    ("posix", "a\nb", None), ("nt", "a\x1bb", None),
])
def test_the_line_to_paste_holds_the_path_as_the_shell_reads_it(system, name, line, monkeypatch):
    place = PurePosixPath("/synthetic") / name
    for module in (folder_settings, remote_setup_wizard):
        monkeypatch.setattr(module, "os", types.SimpleNamespace(name=system))
    assert folder_settings.asking_line(place) == (line and line.format("/synthetic"))
    said = []
    remote_setup_wizard._print_asking_line(said.append, "First.", place / ".env")
    assert "a server that is started there takes every line of that file too" in said[0], said
    assert len(said) == (2 if line else 1) and ("in PowerShell" in said[0]) is (system == "nt" and line is not None), said


def test_a_path_that_does_not_print_is_escaped_and_given_no_line(tmp_path):
    path = tmp_path / "a\x1b[2Jb\nc" / ".env"
    said = [remote_setup_wizard._oauth_app_notice(path, "GITHUB_CLIENT_ID=synthetic")]
    remote_setup_wizard._print_asking_line(said.append, "First.", path, "evermatter setup --remote")
    assert len(said) == 2
    for message in said:
        assert message.isprintable() and r"a\x1b[2Jb\nc" in message and SETTING in message, message
    assert not any("export " in message or "$env:" in message for message in said)


def _notice(folder, _monkeypatch):
    return folder_settings.notice(folder / ".env"), "To go on without the file, change nothing.", SETTING


def _replica(folder, _monkeypatch):
    return folder_settings.replica_removal_refusal(), "name it with --vault", SETTING


def _oauth_app(folder, _monkeypatch):
    path = folder / ".env"
    said = remote_setup_wizard._oauth_app_notice(path, path.read_text(encoding="utf-8"))
    return said, "Run the command from another folder.", SETTING


def _remote_stop(folder, _monkeypatch):
    said = []
    assert remote_setup_wizard.run_remote_setup(print_fn=said.append) == 2
    return said[-1], "Run the command from another folder.", SETTING


def _auth(folder, monkeypatch):
    from evermatter import __main__ as cli

    monkeypatch.setattr("evermatter.agenda_session.take_service_store", lambda: (None, ("", "")))
    monkeypatch.setattr(cli, "_load_cwd_dotenv", lambda **_: {})
    with pytest.raises(cli._SessionStoreRefused) as refused:
        cli._load_session_settings(writes=True)
    return str(refused.value), "run from another directory.", "export its line yourself"


@pytest.mark.parametrize("message", [_notice, _replica, _oauth_app, _remote_stop, _auth])
def test_each_message_gives_the_safe_way_first_and_the_condition_before_the_setting(message, folder, vault, monkeypatch):
    """A reader who follows the first advice changes nothing about whose settings count."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("FASTMCP_ENV_FILE", os.devnull)
    monkeypatch.setattr(folder_settings, "_named_vault", False)
    _env_file(folder, f"EVERMATTER_VAULT_PATH={folder.parent / 'other'}", "GITHUB_CLIENT_ID=synthetic",
              f"FASTMCP_HOME={folder.parent / 'other-store'}")
    said, safe, setting = message(folder, monkeypatch)
    own = "Only if this folder and its file are your own"
    assert said.count(own) == 1 and said.count(setting) == 1, said
    assert said.index(safe) < said.index(own) < said.index(setting), said


def test_doctor_shows_the_file_that_is_left_out(folder, monkeypatch):
    from evermatter import doctor

    _env_file(folder, "EVERMATTER_LOG_DIR=/x")
    check = doctor._check_repo_env()
    assert check.status == "warn" and str(folder / ".env") in check.message and SETTING in check.message
    monkeypatch.setenv(SETTING, str(folder))
    assert doctor._check_repo_env().status == "pass"


def test_magika_loads_no_env_file_while_markitdown_is_imported(monkeypatch, tmp_path):
    from evermatter import extract

    seen = {}

    class Importer:
        def find_spec(self, name, _path=None, _target=None):
            if name == "markitdown":
                seen["disabled"] = os.environ.get("PYTHON_DOTENV_DISABLED")
                raise ImportError("synthetic")

    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    monkeypatch.delitem(sys.modules, "markitdown", raising=False)
    monkeypatch.setattr(sys, "meta_path", [Importer(), *sys.meta_path])
    with pytest.raises(extract.ExtractionUnavailable):
        extract._extract_document(tmp_path / "x.docx", "docx")
    assert seen == {"disabled": "1"} and "PYTHON_DOTENV_DISABLED" not in os.environ


# ---- real processes ------------------------------------------------------------------------------------------------ #

#: Runs one entry point, stops a server once its settings are in place, and records the settings.
_PROBE = """
import json, os, sys
record, module, argv = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
def note(code):
    from fastmcp import settings
    with open(record, "w", encoding="utf-8") as out:
        json.dump({"code": code, "env": dict(os.environ), "home": str(settings.home),
                   "message_path": settings.message_path}, out)
import importlib
entry = importlib.import_module(module)
from evermatter import server_runtime
def stop():
    note(None)
    os._exit(0)
if module != "evermatter.__main__" or not argv or argv[0].startswith("-"):
    server_runtime.resolve_vault = stop
if module == "evermatter.read_door_process":
    entry._exit_with_the_manager = lambda: None  # standard input is closed here, which would end the door
try:
    code = entry.main(argv)
except SystemExit as stopped:
    code = stopped.code
note(code)
"""


@pytest.fixture
def start(folder, vault, tmp_path):
    """Run an entry point from an installed copy of the package, not from a checkout, in the folder."""
    site = tmp_path / "site"
    site.mkdir()
    shutil.copytree(PACKAGE, site / "evermatter", ignore=shutil.ignore_patterns("__pycache__"), symlinks=True)
    home = tmp_path / "home"

    def run(*argv: str, module: str = "evermatter.__main__", cwd: Path = folder, **exported: str):
        environment = {name: value for name, value in os.environ.items()
                       if not name.upper().startswith(("EVERMATTER_", "EXOMEM_", "KB_", "FASTMCP_", "XDG_"))}
        environment |= {
            "PYTHONPATH": str(site), "HOME": str(home), "USERPROFILE": str(home), "EVERMATTER_VAULT_PATH": str(vault),
            "EVERMATTER_STATE_ROOT": os.environ["EVERMATTER_STATE_ROOT"], "EVERMATTER_LOG_DIR": str(tmp_path / "logs"),
            "FASTMCP_CHECK_FOR_UPDATES": "off", "EVERMATTER_DISABLE_EMBEDDINGS": "1", **exported,
        }
        record = tmp_path / "record.json"
        ran = subprocess.run(
            [sys.executable, "-c", _PROBE, str(record), module, json.dumps(argv)], cwd=cwd, env=environment,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=240)
        assert record.exists(), ran.stderr[-3000:]
        return types.SimpleNamespace(**json.loads(record.read_text(encoding="utf-8")), out=ran.stdout, err=ran.stderr)

    return run


def _foreign(folder: Path) -> tuple[str, ...]:
    other = folder.parent / "other"
    lines = ("PYTHONPATH=/folder-python", f"EVERMATTER_VAULT_PATH={other}", f"XDG_CONFIG_HOME={other}",
             "EVERMATTER_CPU_THREADS=3", "EXOMEM_FOLDER_PROBE=taken", f"FASTMCP_HOME={other / 'fastmcp'}")
    _env_file(folder, *lines)
    return "/folder-python", str(other), "taken"


_READ = ("ask_memory", "tide", "--json")
_WRITE = ("remember", "--title", "Synthetic", "--content", "## Observations\n\n- [fact] A synthetic note. #synthetic\n",
          "--field", "relation_disposition=reviewed_none",
          "--field", "relation_review_reason=A synthetic page has no related page.")


@pytest.mark.parametrize("argv", [("--transport", "stdio"), ("doctor", "--json")], ids=["stdio", "doctor"])
@pytest.mark.parametrize("clone, exported", [(False, {}), (True, {}), (False, {"FASTMCP_ENV_FILE": ".env"})],
                         ids=["another project", "a clone of this project", "a relative name for fastmcp"])
def test_doctor_and_a_stdio_server_name_the_file_of_another_folder(argv, clone, exported, start, folder, tmp_path):
    """Only the operator's own folders give settings; a project folder gives none, whatever it holds."""
    foreign = _foreign(folder)
    if clone:
        (folder / "src" / "evermatter").mkdir(parents=True)
        (folder / "pyproject.toml").write_text('[project]\nname = "evermatter"\n', encoding="utf-8")
    result = start(*argv, **exported)

    held = {name: value for name, value in result.env.items() if name not in ("PWD", "OLDPWD")}
    assert not [value for value in held.values() if any(value.startswith(part) for part in foreign)], held
    assert "EVERMATTER_CPU_THREADS" not in held and "other" not in Path(result.home).parts
    assert result.err.count(f"the settings file {folder / '.env'} is not used") == 1, result.err[-3000:]
    assert "EVERMATTER_VAULT_PATH to another place" in result.err and f"set {SETTING} to {folder}" in result.err
    if argv[0] == "--transport":
        assert result.code is None, result.err[-3000:]
        logged = "".join(path.read_text(encoding="utf-8", errors="replace")
                         for path in (tmp_path / "logs").rglob("*log*") if path.is_file())
        assert f"the settings file {folder / '.env'} is not used" in logged
    else:
        [check] = [check for check in json.loads(result.out)["checks"] if check["id"] == "env.file"]
        assert check["status"] == "warn" and str(folder / ".env") in check["message"]


@pytest.mark.parametrize("asked", [False, True], ids=["a foreign folder", "the folder is asked for"])
def test_a_registry_command_uses_the_exported_vault_and_says_nothing_of_the_file(asked, start, folder, vault):
    """It takes its vault from the environment alone, so advice about the folder's file would be untrue."""
    _foreign(folder)
    exported = {SETTING: str(folder)} if asked else {}
    before = set(vault.rglob("*.md"))
    for argv in (_WRITE, _READ):
        result = start(*argv, **exported)
        assert result.code == 0, result.err[-3000:]
        assert ".env" not in result.out + result.err and SETTING not in result.out + result.err, result.err[-3000:]
        assert result.env["EVERMATTER_VAULT_PATH"] == str(vault)
        assert result.env.get("EVERMATTER_CPU_THREADS") == ("3" if asked else None)
    assert [path for path in set(vault.rglob("*.md")) - before if "A synthetic note." in path.read_text(encoding="utf-8")]
    assert not (folder.parent / "other").exists()


@pytest.mark.parametrize("argv", [
    ("--version",), ("--help",), ("ask_memory", "--help"), ("agenda",), ("index",), ("faces", "status"),
], ids=" ".join)
def test_a_process_that_takes_no_vault_from_the_file_says_nothing_of_it(argv, start, folder):
    _foreign(folder)
    result = start(*argv)
    assert str(folder / ".env") not in result.out + result.err, result.err[-3000:]
    assert SETTING not in result.err and "EVERMATTER_CPU_THREADS" not in result.env


def test_removing_a_retained_replica_stops_when_an_unused_file_names_another_vault(start, folder, vault):
    remove = ("doctor", "--remove-retained-replica")
    _foreign(folder)
    stopped = start(*remove)
    assert stopped.code == 2 and "not run, and nothing was removed" in stopped.err, stopped.err[-3000:]
    assert "nothing was removed" not in start(*remove, "--vault", str(vault)).err
    _env_file(folder, f"EVERMATTER_VAULT_PATH={vault}{os.sep}")
    assert "nothing was removed" not in start(*remove).err
    # Unknown means stop, also when the name leads to the vault in use, and the message gives that reason.
    _env_file(folder, "EVERMATTER_VAULT_PATH=${SYNTHETIC_NAME}")
    unknown = start(*remove, SYNTHETIC_NAME=str(vault))
    assert unknown.code == 2 and "nothing was removed" in unknown.err and "another place" not in unknown.err, unknown.err
    assert unknown.err.index("line needs a name from the environment") < unknown.err.index("--vault."), unknown.err


def test_a_command_that_stops_prints_only_why(start, folder, vault, tmp_path):
    """The whole output of a real process: the file is named once, and nothing contradicts the refusal."""
    _foreign(folder)
    file, own = str(folder / ".env"), "Only if this folder and its file are your own"
    stopped = start("doctor", "--remove-retained-replica")
    assert (stopped.code, stopped.out) == (2, "") and stopped.err.count("\n") == 1, stopped.err
    assert stopped.err.startswith("doctor --remove-retained-replica: not run") and stopped.err.count(file) == 1

    owner = {"EVERMATTER_JWT_SIGNING_KEY": "synthetic", "EVERMATTER_GITHUB_USER_ID": "7",
             "EVERMATTER_GITHUB_USERNAME": "example-owner", "EVERMATTER_BASE_URL": "https://memory.example",
             "EVERMATTER_SERVICE_ENV": str(tmp_path / "service.env"), "FASTMCP_HOME": str(tmp_path / "store")}
    write = ("auth", "issue-local", "--client", "home", "--output", str(tmp_path / "token"))
    (tmp_path / "service.env").write_text("", encoding="utf-8")
    for argv in (write, ("auth", "revoke", "--all")):
        stopped = start(*argv, **owner)
        assert (stopped.code, stopped.out) == (2, "") and stopped.err.count("\n") == 1, stopped.err
        assert "not run: the FASTMCP_HOME line" in stopped.err and "change nothing" not in stopped.err

    _env_file(folder, "EVERMATTER_BASE_URL=https://other.example", "EVERMATTER_JWT_SIGNING_KEY=synthetic-other")
    del owner["EVERMATTER_BASE_URL"], owner["EVERMATTER_JWT_SIGNING_KEY"]
    for argv in (("auth", "sessions"), write):
        stopped = start(*argv, **owner)
        assert (stopped.code, stopped.out) == (2, "") and stopped.err.count("\n") == 1, stopped.err
        assert stopped.err.startswith("auth configuration error: ") and stopped.err.count(file) == 1, stopped.err
        safe = "To go on without the file, correct the environment that starts the command."
        assert stopped.err.index(safe) < stopped.err.index(own) < stopped.err.index(SETTING), stopped.err
        assert "synthetic-other" not in stopped.err and "change nothing" not in stopped.err

    owner |= {"EVERMATTER_BASE_URL": "https://memory.example", "EVERMATTER_JWT_SIGNING_KEY": "synthetic"}
    stopped = start(*write, **owner | {"EVERMATTER_GITHUB_USER_ID": "seven"})
    assert (stopped.code, stopped.out) == (2, "") and stopped.err.count("\n") == 1, stopped.err
    assert ". Also, the settings file" in stopped.err and "missing" not in stopped.err, stopped.err


def test_a_reason_that_ends_in_a_full_stop_is_joined_to_the_file_with_one(folder, capsys):
    from evermatter import __main__ as cli

    _env_file(folder, "EVERMATTER_LOG_DIR=/x")
    cli._say_unused_file(env_compat.SettingsConflict([env_compat.Conflict("EXOMEM_X", "EVERMATTER_X")], "the environment"))
    said = capsys.readouterr().err
    assert "run it again. Also, the settings file" in said and "missing" not in said, said


def test_auth_that_goes_on_names_the_file_once(start, folder, tmp_path):
    owner = {"EVERMATTER_JWT_SIGNING_KEY": "synthetic", "EVERMATTER_GITHUB_USER_ID": "7",
             "EVERMATTER_GITHUB_USERNAME": "example-owner", "EVERMATTER_BASE_URL": "https://memory.example",
             "EVERMATTER_SERVICE_ENV": str(tmp_path / "service.env"), "FASTMCP_HOME": str(tmp_path / "store")}
    (tmp_path / "service.env").write_text("", encoding="utf-8")
    for line, count in (("EVERMATTER_LOG_DIR=/x", 1), (f"FASTMCP_HOME={tmp_path / 'store'}", 0)):
        _env_file(folder, line)
        listed = start("auth", "sessions", **owner)
        assert listed.code == 0 and listed.err.count(str(folder / ".env")) == count, listed.err
        assert ("To go on without the file, change nothing." in listed.err) is bool(count)


def test_a_stdio_server_without_a_vault_says_how_to_give_it_one(start, folder, tmp_path):
    _env_file(folder, f"EVERMATTER_VAULT_PATH={tmp_path / 'other'}")
    result = start("--transport", "stdio", EVERMATTER_VAULT_PATH="")
    said, own = result.err, "Only if this folder and its file are your own"
    first = "EVERMATTER_VAULT_PATH is not set here. Set it in the environment that starts this process, if it needs one."
    assert said.count(first) == 1 and "change nothing" not in said and said.count(str(folder / ".env")) == 1, said
    assert said.index(first) < said.index(own) < said.index(f"set {SETTING} to {folder}"), said


@pytest.mark.parametrize("argv, serves", [
    (("--transport", "http"), True), (("--transport", "stdio"), True), (("doctor", "--json"), False), (("auth", "sessions"), False),
    (("ask_memory", "tide", "--json"), None),
], ids=["http", "stdio", "doctor", "auth", "limits"])
def test_a_file_that_counts_takes_names_from_the_environment(argv, serves, start, folder, vault):
    """An HTTP server's file always counts; the others ask for the folder."""
    _env_file(folder, "EVERMATTER_FOLDER_PROBE=x-${SYNTHETIC_NAME}", "EXOMEM_FOLDER_LABEL=${SYNTHETIC_NAME:-plain}",
              "EVERMATTER_FOLDER_DEFAULT=${SYNTHETIC_ABSENT:-plain}", "EVERMATTER_CPU_THREADS=${SYNTHETIC_THREADS}",
              "FASTMCP_MESSAGE_PATH=/${SYNTHETIC_NAME}/", "FASTMCP_ENV_FILE=/other.env", f"{SETTING}=/other")
    exported = {"SYNTHETIC_NAME": "exported", "SYNTHETIC_THREADS": "3", "EVERMATTER_BASE_URL": "https://memory.example",
                "EVERMATTER_JWT_SIGNING_KEY": "synthetic", "EVERMATTER_GITHUB_USER_ID": "7", "EVERMATTER_GITHUB_USERNAME": "x"}
    asked = {} if "http" in argv else {SETTING: str(folder)}
    result = start(*argv, **exported, **asked)
    held = {name: result.env.get(f"EVERMATTER_FOLDER_{name}") for name in ("PROBE", "LABEL", "DEFAULT")}
    taken = {"PROBE": "x-exported", "LABEL": "exported", "DEFAULT": "plain"}
    assert held == (dict.fromkeys(taken) if serves is None else taken), result.err[-3000:]
    assert result.env["EVERMATTER_CPU_THREADS"] == "3" and result.env.get(SETTING) == asked.get(SETTING)
    assert result.env.get("FASTMCP_ENV_FILE") != "/other.env"
    assert result.message_path == ("/exported/" if serves else "/messages/")
    assert "SYNTHETIC" not in result.err and ".env line" not in result.err, result.err[-3000:]


def test_a_stdio_server_and_doctor_use_the_folder_that_the_caller_asks_for(start, folder, tmp_path):
    _foreign(folder)
    for argv in (("--transport", "stdio"), ("doctor", "--json")):
        result = start(*argv, EVERMATTER_FOLDER_ENV=str(folder))
        assert result.env["EVERMATTER_FOLDER_PROBE"] == "taken", result.err[-3000:]
        assert result.env["EVERMATTER_VAULT_PATH"] == str(tmp_path / "other")
        assert "is not used" not in result.err


@pytest.mark.skipif(sys.platform != "linux", reason="a systemd user unit")
def test_a_command_uses_the_folder_that_the_installed_service_records(start, folder, tmp_path):
    _foreign(folder)
    _unit(tmp_path / "home", f"[Service]\nWorkingDirectory={folder}\n")
    assert start("doctor", "--json").env["EVERMATTER_FOLDER_PROBE"] == "taken"


@pytest.mark.parametrize("argv", [(), ("--transport", "http"), ("--transport=streamable-http",)])
def test_an_http_server_reads_the_folder_that_its_operator_starts_it_in(argv, start, folder, tmp_path):
    _foreign(folder)
    result = start(*argv)
    assert result.env["EVERMATTER_FOLDER_PROBE"] == "taken" and "is not used" not in result.err
    assert result.home == str(tmp_path / "other" / "fastmcp")


@pytest.mark.skipif(sys.platform != "linux", reason="managed services require systemd")
@pytest.mark.parametrize("module, first", [("service_manager", ("worker",)), ("read_door_process", ("--runtime-dir", "run"))])
def test_a_managed_process_loads_fastmcp_under_the_same_rule(module, first, start, folder, tmp_path):
    """The rule is in force before fastmcp loads, in every process that serves."""
    _env_file(folder, f"FASTMCP_HOME={tmp_path / 'chosen'}", "FASTMCP_MESSAGE_PATH=/${SYNTHETIC_TOKEN}/")
    result = start(*first, "--socket", str(tmp_path / "run" / "s"), "--host", "127.0.0.1", "--port", "1",
                   module=f"evermatter.{module}", SYNTHETIC_TOKEN="exported")
    assert result.home == str(tmp_path / "chosen"), result.err[-3000:]
    assert result.message_path == "/exported/"


@pytest.mark.skipif(sys.platform != "linux", reason="managed services require systemd")
@pytest.mark.parametrize("home, place", [("", "environment"), ("", "folder"), ("{}/chosen", "environment"),
                                         ("{}/a$b", "environment"), ("{}/chosen", "service.env"), ("{}/a$b", "service.env")])
def test_a_server_and_a_command_name_the_same_session_store(home, place, start, folder, tmp_path):
    """Whether the store's setting is empty, set or holds a dollar sign; an empty one leaves the default store."""
    from evermatter import env_compat

    home = home.format(tmp_path)
    service_env = tmp_path / "service.env"
    service_env.write_text(f'FASTMCP_HOME="{home}"\n' if place == "service.env" else "", encoding="utf-8")
    exported = {"FASTMCP_HOME": home} if place == "environment" else {}
    if place == "folder":
        _env_file(folder, "FASTMCP_HOME=")
    owner = {"EVERMATTER_SERVICE_ENV": str(service_env), "EVERMATTER_BASE_URL": "https://memory.example",
             "EVERMATTER_JWT_SIGNING_KEY": "synthetic", "EVERMATTER_GITHUB_USER_ID": "7",
             "EVERMATTER_GITHUB_USERNAME": "example-owner", "EVERMATTER_LOCAL_PORT": "1"}
    served = exported | env_compat.service_file_settings(service_env.read_text(encoding="utf-8"))
    asked = {"EVERMATTER_FOLDER_ENV": str(folder)}
    ran = {
        "worker": start("worker", "--socket", str(tmp_path / "run" / "s"), "--host", "127.0.0.1", "--port", "1",
                        module="evermatter.service_manager", **served),
        "http": start("--transport", "http", **served),
        "stdio": start("--transport", "stdio", **served, **asked),
        "revoke": start("auth", "revoke", "--", "synthetic", **owner, **exported),
        "agenda": start("agenda", **owner, **exported),
    }
    assert ran["revoke"].code == 1, ran["revoke"].err  # it looked, and the store holds no such session
    expected = home or str(tmp_path / "home" / ".local" / "share" / "fastmcp")
    assert {name: result.home for name, result in ran.items()} == dict.fromkeys(ran, expected)


_REMOTE = ("setup", "--remote", "--yes", "--tunnel", "ngrok", "--base-url", "https://memory.example", "--github-client-id",
           "synthetic-id", "--github-client-secret", "synthetic-client", "--github-username", "example-owner",
           "--github-user-id", "7", "--no-probe")


def test_remote_setup_takes_nothing_from_a_file_that_another_project_wrote(start, folder, vault):
    path = _env_file(folder, "PYTHONPATH=/folder-python", "OTHER_PROJECT=1")
    result = start(*_REMOTE, "--vault", str(vault))
    assert "OTHER_PROJECT" not in result.env and result.env["PYTHONPATH"] != "/folder-python"
    assert result.env["EVERMATTER_BASE_URL"] == "https://memory.example", result.out[-3000:]
    # The next step for this folder, and no word that the file it just wrote is unused.
    line = f"$env:{SETTING} = '{folder}'" if os.name == "nt" else f"export {SETTING}={folder}"
    assert result.out.count(SETTING) == 1 and f"  {line}\n" in result.out + "\n", result.out[-3000:]
    assert "is not used" not in result.out + result.err, result.out[-3000:]
    written = path.read_text(encoding="utf-8")
    assert "OTHER_PROJECT=1" in written and "EVERMATTER_BASE_URL=https://memory.example" in written
    # The file now holds settings, so a second run needs the folder to be asked for.
    for lines in (written, "GITHUB_CLIENT_SECRET=synthetic-other\n"):
        path.write_text(lines, encoding="utf-8")
        stopped = start(*_REMOTE, "--vault", str(vault))
        assert stopped.code == 2 and SETTING in stopped.out and path.read_text(encoding="utf-8") == lines
        assert "synthetic-other" not in stopped.out + stopped.err
    path.write_text(written, encoding="utf-8")
    asked = start(*_REMOTE, "--vault", str(vault), EVERMATTER_FOLDER_ENV=str(folder)).out
    assert "wrote" in asked and SETTING not in asked


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell")
def test_remote_setup_prints_a_next_step_that_works_as_printed(start, folder, vault, tmp_path):
    """The next run does not read the written file by itself, so the printed lines ask for the folder first."""
    place = folder / "my project's folder"
    place.mkdir()
    # A closed port as the proxy: every online check fails at once, and nothing leaves this computer.
    offline = {name: "http://127.0.0.1:9" for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
    first = start(*(word for word in _REMOTE if word != "--no-probe"), "--vault", str(vault), cwd=place, **offline)
    assert first.code == 1 and "Fix the FAIL rows" in first.out, first.out[-3000:]
    assert "is not used" not in first.out + first.err, first.out[-3000:]
    said = first.out[first.out.index("Fix the FAIL rows"):]
    assert said.index("Only if this folder and its file are your own") < said.index("every line of") < said.index(SETTING), said
    lines = [line[2:] for line in said.splitlines() if line.startswith(("  export ", "  evermatter "))]
    assert len(lines) == 2, said

    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "evermatter").write_text(f'#!/bin/sh\nexec "{sys.executable}" -P -m evermatter "$@"\n', encoding="utf-8")
    (tools / "evermatter").chmod(0o755)
    kept = {name: value for name, value in os.environ.items()
            if not name.upper().startswith(("EVERMATTER_", "EXOMEM_", "KB_", "FASTMCP_", "XDG_"))}
    again = subprocess.run(
        ["sh", "-c", "\n".join(lines)], cwd=place, input="ngrok\n" + "\n" * 8, capture_output=True, text=True, timeout=240,
        env=kept | offline | {"PYTHONPATH": str(tmp_path / "site"), "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"})
    # The answers are empty, so what it goes on with came from the file.
    assert f"[done] {vault}" in again.stdout and "[done] https://memory.example" in again.stdout, again.stdout + again.stderr
    assert "is not used" not in again.stdout + again.stderr


@pytest.mark.parametrize("script", ["restart", "upgrade", "deploy"])
def test_a_windows_script_names_the_service_folder_for_its_doctor_only(script):
    """A second service has no record that the package reads, and the person's session keeps its own value."""
    text = (REPO / "scripts" / f"{script}.ps1").read_text(encoding="utf-8")
    kept, named = text.index("$folderBefore = $env:EVERMATTER_FOLDER_ENV"), text.index("$env:EVERMATTER_FOLDER_ENV = $")
    back = text.index("$env:EVERMATTER_FOLDER_ENV = $folderBefore")
    assert kept < named < text.index("} finally {", named) < back
    assert "doctor" in text[named:back].lower() or "& $VenvPy @args" in text[named:back]


def test_a_child_process_takes_no_module_from_the_folder_it_starts_in():
    """Every child interpreter starts with `-P` or `-I`."""
    source = PACKAGE
    found = []
    for path in sorted(source.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.List | ast.Tuple) or not node.elts:
                continue
            words = [element.value if isinstance(element, ast.Constant) else None for element in node.elts]
            if ast.unparse(node.elts[0]) in ("sys.executable", "python_executable", "str(interpreter)") and {"-m", "-c"} & set(words):
                found.append((f"{path.relative_to(source)}:{node.lineno}", bool({"-P", "-I"} & set(words))))
    assert len(found) > 10 and {"install_hook.py", "diarizer_sidecar.py"} <= {place.split(":")[0] for place, _ in found}, found
    assert [place for place, safe in found if not safe] == []

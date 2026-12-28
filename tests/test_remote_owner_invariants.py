"""The owner binding can only come from the host's own service environment.

`EVERMATTER_OWNER_OAUTH_SUBJECT` is read from the process environment, which the
service fills from its unit's environment file and the working directory's
`.env` -- never from the vault. So two things must stay true for no remote or
synced writer to promote itself: no product command, REST route or transfer
route can write an environment file, and no environment file is loaded from
the vault root. Both are pinned here structurally, the second behaviourally too.
"""

from __future__ import annotations

import ast
import functools
import os
from pathlib import Path

import pytest

from evermatter import server_runtime

SRC = Path(__file__).resolve().parents[1] / "src" / "evermatter"
_WRITE_CALLS = {"write_text", "write_bytes", "open", "replace", "rename", "write", "touch"}
_ENV_MARKERS = (".env", "env_path", "service_env", "environment_file", "dotenv")
_LOADERS = {"load_dotenv", "load_dotenv_func", "dotenv_values", "dotenv_settings", "compared_settings", "DotEnv"}


@functools.cache
def _sources() -> tuple[tuple[str, str, str], ...]:
    """Each package module's name, source text and case-folded text, read once per run."""
    return tuple(
        (str(path.relative_to(SRC)), text, text.casefold())
        for path in sorted(SRC.rglob("*.py"))
        for text in [path.read_text(encoding="utf-8")]
    )


@functools.cache
def _tree(name: str) -> ast.Module:
    return ast.parse(next(text for module, text, _ in _sources() if module == name))


def _modules(*words: str) -> list[tuple[str, ast.Module]]:
    """The modules whose source names any of `words`, ignoring case, each parsed once per run.

    Parsing the whole package was most of this module's time. A scan for a name or a marker finds nothing in a
    file whose text never names it, so only the files that do are parsed.
    """
    folded = [word.casefold() for word in words]
    return [(name, _tree(name)) for name, _, text in _sources() if any(word in text for word in folded)]


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _reads_only_given_text(call: ast.Call) -> bool:
    """Whether a loader call names no path, and gives the loader its text: without a `stream` it looks for a file itself."""
    named = {keyword.arg: keyword.value for keyword in call.keywords}
    paths = [*call.args[:1], *(value for name, value in named.items() if name in (None, "dotenv_path"))]
    stream = named.get("stream")
    return all(isinstance(path, ast.Constant) and path.value is None for path in paths) and (
        isinstance(stream, ast.Call) and _call_name(stream) == "StringIO"
    )


@pytest.mark.parametrize("call, exempt", [
    ("DotEnv(None, stream=StringIO(text), interpolate=False)", True), ("dotenv_values(stream=io.StringIO(text))", True),
    ("dotenv_values(None)", False), ("load_dotenv(None)", False), ("load_dotenv()", False),
    ("dotenv_values(None, stream=None)", False), ("dotenv_values(path, stream=StringIO(text))", False),
    ("load_dotenv(dotenv_path=path, stream=StringIO(text))", False), ("dotenv_values(None, stream=open(path))", False),
    ("dotenv_values(stream=StringIO(text), **more)", False),
])
def test_a_loader_reads_only_given_text_when_it_gets_no_path_and_a_text_stream(call: str, exempt: bool) -> None:
    assert _reads_only_given_text(ast.parse(call, mode="eval").body) is exempt


def _importers(modules: list[tuple[str, ast.Module]], target: str) -> set[str]:
    found: set[str] = set()
    for name, tree in modules:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported = [node.module or ""] + [
                    f"{node.module}.{alias.name}" if node.module else alias.name
                    for alias in node.names
                ]
            elif isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            else:
                continue
            if any(item.split(".")[-1] == target for item in imported):
                found.add(name)
    return found


def test_only_the_operator_setup_wizard_writes_an_environment_file() -> None:
    writers: set[str] = set()
    for name, tree in _modules(*_ENV_MARKERS):
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node) in _WRITE_CALLS:
                text = ast.unparse(node).casefold()
                if any(marker in text for marker in _ENV_MARKERS):
                    writers.add(name)
    assert writers == {"remote_setup_wizard.py"}

    # ...and that writer is reachable only from the operator's CLI, never from
    # a product command, a REST route, a transfer route or the MCP server.
    def importers(target: str) -> set[str]:
        return _importers(_modules(target), target)

    assert importers("remote_setup_wizard") <= {"setup_wizard.py", "__main__.py"}
    # `rename_migration` is the operator's `setup --migrate` body: only the setup wizard runs it
    # (never a product command, route or server), so it may reach the wizard it belongs to.
    # `antigravity_plugin` is the body of `install-hook --client antigravity`. It asks the wizard for the route to
    # the server and writes no environment file.
    assert importers("setup_wizard") <= {"__main__.py", "rename_migration.py", "antigravity_plugin.py"}
    assert importers("rename_migration") <= {"setup_wizard.py"}
    assert importers("antigravity_plugin") <= {"__main__.py"}


#: Every in-process `.env` loader must resolve its file through one of these
#: shared `dotenv_guard` helpers rather than naming `<cwd>/.env` itself, so
#: the vault refusal lives in exactly one place.
_GUARD_HELPERS = ("working_directory_dotenv", "dotenv_load_guard")


def test_every_env_file_loader_reads_only_the_working_directory_env() -> None:
    """Structural pin: each `.env` loader in the package resolves its file
    through the shared `dotenv_guard` helpers (which return `None` instead of
    a vault-held file), or is the setup wizard reloading the file it just
    wrote (already validated by the write-time guard before that reload is
    ever reached). It does not by itself prove the guard refuses correctly;
    the behavioural tests below -- and `tests/test_dotenv_guard.py` -- do
    that."""
    offenders: list[str] = []
    for name, tree in _modules(*_LOADERS):
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [
                node
                for node in ast.walk(function)
                if isinstance(node, ast.Call) and _call_name(node) in _LOADERS
            ]
            if not calls:
                continue
            if (name, function.name) == ("remote_setup_wizard.py", "_load_env"):
                # Reloads the file the operator's setup command just wrote,
                # at a location `run_remote_setup` already guarded before writing.
                continue
            if name == "env_compat.py" and function.name in {"load_dotenv", "dotenv_settings", "compared_settings"}:
                # Map the names of a path that their caller has already guarded;
                # each caller is checked here, because both are loader names.
                continue
            if name == "env_compat.py" and function.name in {"settings_in", "expanded_in"} and all(
                map(_reads_only_given_text, calls)
            ):
                # Exempt only while each loader in it gets the text that its caller holds, and no path; it sets nothing.
                continue
            if (name, function.name) == ("agenda_session.py", "_read_service_env") and not (
                function.args.args or function.args.posonlyargs or function.args.kwonlyargs
                or function.args.vararg or function.args.kwarg
            ):
                # Exempt only while it takes no path: it reads the installer's service.env, which it locates itself through
                # `credentials.service_env_path()` (a caller-set
                # EVERMATTER_SERVICE_ENV can name another file), never a working-directory `.env`. On
                # systemd the service's unit loads the same file; launchd keeps the values set at install.
                # Routing it through `dotenv_guard` would import vault code, which `evermatter agenda` must
                # not load (`test_agenda_client.py::test_the_subcommand_loads_no_registry_vault_store_or_query_code`).
                continue
            if (name, function.name) == ("managed_stop.py", "_file_placement"):
                # Decodes the loaded unit's EnvironmentFile text only to compare its placement
                # with the binding. It sets nothing, so a planted file can only make that check refuse.
                continue
            source = ast.unparse(function)
            if any(f"{helper}(" in source for helper in _GUARD_HELPERS):
                continue
            offenders.append(f"{name}:{function.name}")
    assert offenders == []
    # The shared guard itself still derives its default candidate from the
    # working directory.
    guard = next(
        node
        for node in ast.walk(_tree("dotenv_guard.py"))
        if isinstance(node, ast.FunctionDef) and node.name == "dotenv_load_guard"
    )
    assert "path.parent.resolve()" in ast.unparse(guard)
    convenience = next(
        node
        for node in ast.walk(_tree("dotenv_guard.py"))
        if isinstance(node, ast.FunctionDef) and node.name == "working_directory_dotenv"
    )
    assert "Path.cwd() / '.env'" in ast.unparse(convenience)


class _Stop(Exception):
    pass


def _start_until_dotenv(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Run local startup up to the `.env` step; return what the loader was given."""
    loaded: list[Path] = []

    def recording_loader(*, dotenv_path: Path, override: bool) -> None:
        from dotenv import load_dotenv

        loaded.append(Path(dotenv_path))
        load_dotenv(dotenv_path=dotenv_path, override=override)

    def stop() -> list[str]:
        raise _Stop

    monkeypatch.delenv("EVERMATTER_HOSTED_CELL", raising=False)
    # Register the planted key with monkeypatch first, so anything a loader sets
    # is undone at teardown instead of leaking into later tests.
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "")
    monkeypatch.delenv("EVERMATTER_OWNER_OAUTH_SUBJECT")
    monkeypatch.setattr(server_runtime.env_compat, "promote_legacy", stop)
    with pytest.raises(_Stop):
        server_runtime.initialize_runtime(load_dotenv_func=recording_loader)
    return loaded


def _plant(directory: Path) -> None:
    (directory / ".env").write_text(
        "EVERMATTER_OWNER_OAUTH_SUBJECT=github:4242\n", encoding="utf-8"
    )


def test_startup_loads_the_working_directory_env_file_and_not_the_vault_s(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From a service root outside the vault, only `<cwd>/.env` is loaded; a
    `.env` planted at the vault root is never read."""
    _plant(vault)
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    monkeypatch.chdir(service_root)

    assert _start_until_dotenv(monkeypatch) == [service_root / ".env"]
    assert "EVERMATTER_OWNER_OAUTH_SUBJECT" not in os.environ


@pytest.mark.parametrize("where", ["vault-root", "vault-subdirectory"])
def test_startup_refuses_a_working_directory_env_file_inside_the_vault(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    """A `.env` a remote writer planted in the vault must not become the service's
    configuration just because the service was started from there."""
    cwd = vault if where == "vault-root" else vault / "Knowledge Base"
    _plant(cwd)
    monkeypatch.chdir(cwd)

    with caplog.at_level("WARNING", logger=server_runtime.log.name):
        assert _start_until_dotenv(monkeypatch) == []

    assert "EVERMATTER_OWNER_OAUTH_SUBJECT" not in os.environ
    refusals = [r.getMessage() for r in caplog.records if "dotenv_refused" in r.getMessage()]
    assert len(refusals) == 1
    assert str(cwd.resolve() / ".env") in refusals[0]


def test_startup_refuses_when_the_env_file_itself_names_the_enclosing_vault(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no vault in the process environment, the `.env` that would configure
    it is still refused when it sits inside the vault it names."""
    (vault / ".env").write_text(
        f"EVERMATTER_VAULT_PATH={vault}\nEVERMATTER_OWNER_OAUTH_SUBJECT=github:4242\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("EVERMATTER_VAULT_PATH")
    monkeypatch.chdir(vault)

    assert _start_until_dotenv(monkeypatch) == []
    assert "EVERMATTER_OWNER_OAUTH_SUBJECT" not in os.environ


def test_startup_refuses_a_working_directory_inside_any_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The configured vault may be elsewhere; a directory that is itself a vault
    is still content that remote writers can reach."""
    other = tmp_path / "configured-elsewhere"
    other.mkdir()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(other))
    _plant(vault)
    monkeypatch.chdir(vault)

    assert _start_until_dotenv(monkeypatch) == []
    assert "EVERMATTER_OWNER_OAUTH_SUBJECT" not in os.environ


def test_startup_refuses_an_env_file_that_is_a_symlink_into_the_vault(
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The working directory is outside the vault, but its `.env` resolves to a
    file a remote writer can plant inside it: the file, not just the directory,
    decides."""
    planted = vault / "Knowledge Base" / ".env"
    planted.write_text("EVERMATTER_OWNER_OAUTH_SUBJECT=github:4242\n", encoding="utf-8")
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    (service_root / ".env").symlink_to(planted)
    monkeypatch.chdir(service_root)

    with caplog.at_level("WARNING", logger=server_runtime.log.name):
        assert _start_until_dotenv(monkeypatch) == []

    assert "EVERMATTER_OWNER_OAUTH_SUBJECT" not in os.environ
    refusals = [r.getMessage() for r in caplog.records if "dotenv_refused" in r.getMessage()]
    assert len(refusals) == 1


def test_the_refusal_line_names_the_remedy(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A refused `.env` can stop startup when it held required settings, so the
    one line an operator sees must say what to do."""
    _plant(vault)
    monkeypatch.chdir(vault)
    with caplog.at_level("WARNING", logger=server_runtime.log.name):
        _start_until_dotenv(monkeypatch)
    refusals = [r.getMessage() for r in caplog.records if "dotenv_refused" in r.getMessage()]
    assert len(refusals) == 1
    assert "move the .env out of the vault, or put the settings in service.env" in refusals[0]

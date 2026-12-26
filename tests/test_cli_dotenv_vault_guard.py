"""Every CLI `.env` loader refuses a working-directory `.env` inside a vault,
the same way `server_runtime.initialize_runtime` already does.

`evermatter.__main__._load_cwd_dotenv` backs both the `auth` and `doctor`
commands; `evermatter.runtime_resources.preload_local_dotenv_policy` is the
earlier, native-resource-only read that runs before either. All three now
route through `evermatter.dotenv_guard`.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

_SENTINEL = "EVERMATTER_TEST_DOTENV_SENTINEL"


def _plant(directory: Path) -> None:
    (directory / ".env").write_text(
        f"{_SENTINEL}=from-dotenv\nEVERMATTER_BASE_URL=https://from-dotenv.invalid\n"
        "EVERMATTER_CPU_THREADS=7\n",
        encoding="utf-8",
    )


def _work_in(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Run in `folder` and ask for its `.env`, so that only the vault guard and the conflict rules decide."""
    monkeypatch.chdir(folder)
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(folder))


def _forget_leaked_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (_SENTINEL, "EVERMATTER_BASE_URL", "EVERMATTER_CPU_THREADS"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


# --------------------------------------------------------------------------- #
# auth (evermatter.__main__._build_auth_session_authority)
# --------------------------------------------------------------------------- #


def test_auth_still_loads_a_normal_working_directory_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import __main__ as cli

    service_root = tmp_path / "service-root"
    service_root.mkdir()
    _plant(service_root)
    _work_in(monkeypatch, service_root)
    _forget_leaked_env(monkeypatch)

    with pytest.raises(RuntimeError, match="EVERMATTER_JWT_SIGNING_KEY"):
        # base_url now resolves from the planted .env, so auth proceeds past
        # its own check and fails on the next missing setting instead.
        cli._build_auth_session_authority()
    assert os.environ.get(_SENTINEL) == "from-dotenv"


def test_auth_refuses_a_dotenv_planted_at_the_vault_root(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import __main__ as cli

    _plant(vault)
    _work_in(monkeypatch, vault)
    _forget_leaked_env(monkeypatch)

    with pytest.raises(ValueError, match="EVERMATTER_BASE_URL is required"):
        cli._build_auth_session_authority()
    assert _SENTINEL not in os.environ


def test_auth_refuses_a_working_directory_reached_via_a_symlinked_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import __main__ as cli

    _plant(vault)
    linked_root = tmp_path / "symlinked-service-root"
    linked_root.symlink_to(vault)
    _work_in(monkeypatch, linked_root)
    _forget_leaked_env(monkeypatch)

    with pytest.raises(ValueError, match="EVERMATTER_BASE_URL is required"):
        cli._build_auth_session_authority()
    assert _SENTINEL not in os.environ


def test_auth_refuses_a_symlinked_env_file_into_the_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import __main__ as cli

    planted = vault / "Knowledge Base" / ".env"
    planted.write_text(f"{_SENTINEL}=from-dotenv\n", encoding="utf-8")
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    (service_root / ".env").symlink_to(planted)
    _work_in(monkeypatch, service_root)
    _forget_leaked_env(monkeypatch)

    with pytest.raises(ValueError, match="EVERMATTER_BASE_URL is required"):
        cli._build_auth_session_authority()
    assert _SENTINEL not in os.environ


# --------------------------------------------------------------------------- #
# doctor (evermatter.__main__._doctor_main)
# --------------------------------------------------------------------------- #


class _Stop(Exception):
    pass


def _run_doctor_until_dotenv(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    from evermatter import __main__ as cli
    from evermatter import doctor as doctor_module

    seen: dict[str, str | None] = {}

    def fake_doctor(**_kwargs):
        seen["sentinel"] = os.environ.get(_SENTINEL)
        raise _Stop

    monkeypatch.setattr(doctor_module, "doctor", fake_doctor)
    with pytest.raises(_Stop):
        cli._doctor_main([])
    return seen


def test_doctor_still_loads_a_normal_working_directory_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    _plant(service_root)
    _work_in(monkeypatch, service_root)
    _forget_leaked_env(monkeypatch)

    assert _run_doctor_until_dotenv(monkeypatch) == {"sentinel": "from-dotenv"}


def test_doctor_refuses_a_dotenv_planted_at_the_vault_root(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant(vault)
    _work_in(monkeypatch, vault)
    _forget_leaked_env(monkeypatch)

    assert _run_doctor_until_dotenv(monkeypatch) == {"sentinel": None}


def test_doctor_refuses_a_working_directory_reached_via_a_symlinked_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant(vault)
    linked_root = tmp_path / "symlinked-service-root"
    linked_root.symlink_to(vault)
    _work_in(monkeypatch, linked_root)
    _forget_leaked_env(monkeypatch)

    assert _run_doctor_until_dotenv(monkeypatch) == {"sentinel": None}


def test_doctor_refuses_a_symlinked_env_file_into_the_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = vault / "Knowledge Base" / ".env"
    planted.write_text(f"{_SENTINEL}=from-dotenv\n", encoding="utf-8")
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    (service_root / ".env").symlink_to(planted)
    _work_in(monkeypatch, service_root)
    _forget_leaked_env(monkeypatch)

    assert _run_doctor_until_dotenv(monkeypatch) == {"sentinel": None}


# --------------------------------------------------------------------------- #
# runtime_resources.preload_local_dotenv_policy (native-resource preload,
# runs before either subcommand above)
# --------------------------------------------------------------------------- #


def test_preload_resource_policy_still_reads_a_normal_working_directory_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import runtime_resources

    service_root = tmp_path / "service-root"
    service_root.mkdir()
    _plant(service_root)
    _work_in(monkeypatch, service_root)
    monkeypatch.delenv("EVERMATTER_CPU_THREADS", raising=False)

    runtime_resources.preload_local_dotenv_policy()

    assert os.environ.get("EVERMATTER_CPU_THREADS") == "7"


def test_preload_resource_policy_still_reads_the_exomem_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import runtime_resources

    (tmp_path / ".env").write_text("EXOMEM_CPU_THREADS=3\n", encoding="utf-8")
    _work_in(monkeypatch, tmp_path)
    monkeypatch.delenv("EVERMATTER_CPU_THREADS", raising=False)

    runtime_resources.preload_local_dotenv_policy()

    assert os.environ.get("EVERMATTER_CPU_THREADS") == "3"


def test_preload_resource_policy_refuses_a_dotenv_planted_at_the_vault_root(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import runtime_resources

    _plant(vault)
    _work_in(monkeypatch, vault)
    monkeypatch.delenv("EVERMATTER_CPU_THREADS", raising=False)

    runtime_resources.preload_local_dotenv_policy()

    assert "EVERMATTER_CPU_THREADS" not in os.environ


def test_preload_resource_policy_refuses_a_working_directory_reached_via_a_symlinked_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import runtime_resources

    _plant(vault)
    linked_root = tmp_path / "symlinked-service-root"
    linked_root.symlink_to(vault)
    _work_in(monkeypatch, linked_root)
    monkeypatch.delenv("EVERMATTER_CPU_THREADS", raising=False)

    runtime_resources.preload_local_dotenv_policy()

    assert "EVERMATTER_CPU_THREADS" not in os.environ


def test_preload_resource_policy_refuses_a_symlinked_env_file_into_the_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import runtime_resources

    planted = vault / "Knowledge Base" / ".env"
    planted.write_text("EVERMATTER_CPU_THREADS=7\n", encoding="utf-8")
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    (service_root / ".env").symlink_to(planted)
    _work_in(monkeypatch, service_root)
    monkeypatch.delenv("EVERMATTER_CPU_THREADS", raising=False)

    runtime_resources.preload_local_dotenv_policy()

    assert "EVERMATTER_CPU_THREADS" not in os.environ


# --------------------------------------------------------------------------- #
# exported values the working-directory .env would replace
# --------------------------------------------------------------------------- #


def _plant_store(directory: Path) -> None:
    (directory / ".env").write_text(
        "EVERMATTER_OAUTH_STORAGE_URL=sqlite:////dotenv-store/sessions.db\n", encoding="utf-8"
    )


@pytest.mark.parametrize("asked", [True, False], ids=["the folder is asked for", "the folder is not used"])
def test_issue_local_refuses_to_mint_into_a_store_the_dotenv_swaps_in(
    asked: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A shell that exports one store, run from a folder whose .env names another,
    must not get a token minted into the other store."""
    from evermatter import __main__ as cli
    from evermatter import server_auth

    _plant_store(tmp_path)
    _work_in(monkeypatch, tmp_path)
    if not asked:
        monkeypatch.delenv("EVERMATTER_FOLDER_ENV")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", "sqlite:////exported-store/sessions.db")
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "12345")
    monkeypatch.setenv("EVERMATTER_GITHUB_USERNAME", "owner")
    monkeypatch.setattr(
        server_auth,
        "build_local_session_authority",
        lambda: pytest.fail("minted against an ambiguous store"),
    )
    output = tmp_path / "token"

    assert cli.main(["auth", "issue-local", "--client", "home", "--output", str(output)]) == 2

    error = capsys.readouterr().err
    assert "EVERMATTER_OAUTH_STORAGE_URL" in error
    assert "dotenv-store" not in error and "exported-store" not in error
    assert not output.exists()
    assert os.environ["EVERMATTER_OAUTH_STORAGE_URL"] == "sqlite:////exported-store/sessions.db"


@pytest.mark.parametrize("asked", [True, False], ids=["the folder is asked for", "the folder is not used"])
def test_session_controls_refuse_a_store_the_dotenv_swaps_in(
    asked: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`auth revoke --all` against the .env's store would revoke the wrong sessions."""
    from evermatter import __main__ as cli
    from evermatter import server_auth

    _plant_store(tmp_path)
    _work_in(monkeypatch, tmp_path)
    if not asked:
        monkeypatch.delenv("EVERMATTER_FOLDER_ENV")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", "sqlite:////exported-store/sessions.db")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://kb.example.com/")
    monkeypatch.setattr(
        server_auth,
        "build_session_authority",
        lambda **_kwargs: pytest.fail("revoked against an ambiguous store"),
    )

    assert cli.main(["auth", "revoke", "--all"]) == 2

    assert "EVERMATTER_OAUTH_STORAGE_URL" in capsys.readouterr().err


def test_a_dotenv_exomem_value_conflicts_with_a_different_exported_evermatter_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The conflict check must see `EXOMEM_BASE_URL` in the .env and
    `EVERMATTER_BASE_URL` in the shell as one setting, or a credential command acts on
    the wrong deployment."""
    from evermatter import __main__ as cli

    (tmp_path / ".env").write_text(
        "EXOMEM_BASE_URL=https://dotenv.example.com\n", encoding="utf-8"
    )
    _work_in(monkeypatch, tmp_path)
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://exported.example.com")

    with pytest.raises(cli._DotenvConflict) as conflict:
        cli._load_cwd_dotenv(refuse_conflicts=True)

    assert conflict.value.keys == ["EVERMATTER_BASE_URL"]
    assert os.environ["EVERMATTER_BASE_URL"] == "https://exported.example.com"


def test_a_dotenv_exomem_value_replaces_the_exported_evermatter_value_and_the_warning_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from evermatter import __main__ as cli

    (tmp_path / ".env").write_text(
        "EXOMEM_BASE_URL=https://dotenv.example.com\n", encoding="utf-8"
    )
    _work_in(monkeypatch, tmp_path)
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://exported.example.com")

    cli._load_cwd_dotenv()

    assert "replaces exported EVERMATTER_BASE_URL" in capsys.readouterr().err
    assert os.environ["EVERMATTER_BASE_URL"] == "https://dotenv.example.com"


def test_a_dotenv_that_agrees_with_the_environment_is_no_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refusing every key the shell and the .env share would block a correct setup."""
    from evermatter import __main__ as cli
    from evermatter import server_auth

    class _Reached(Exception):
        pass

    _plant_store(tmp_path)
    _work_in(monkeypatch, tmp_path)
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", "sqlite:////dotenv-store/sessions.db")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://kb.example.com/")

    def reached(**_kwargs):
        raise _Reached

    monkeypatch.setattr(server_auth, "build_session_authority", reached)

    with pytest.raises(_Reached):
        cli.main(["auth", "revoke", "--all"])


def test_auth_takes_only_its_own_settings_from_a_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The auth commands take only Evermatter's own settings, expanded as in every file that counts."""
    from evermatter import __main__ as cli

    monkeypatch.setenv("SYNTHETIC_EXPORTED", "exported-value")
    monkeypatch.setenv("EVERMATTER_CPU_THREADS", "")
    for name in ("SYNTHETIC_FOREIGN", "HTTPS_PROXY", "EVERMATTER_CLOUD_CELL"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    _forget_leaked_env(monkeypatch)
    service_env = os.environ["EVERMATTER_SERVICE_ENV"]
    (tmp_path / ".env").write_text(
        "EXOMEM_BASE_URL=https://memory.example/${SYNTHETIC_EXPORTED}\nSYNTHETIC_FOREIGN=1\n"
        f"{_SENTINEL}=folder-${{SYNTHETIC_FOREIGN}}\n"
        "HTTPS_PROXY=http://proxy.example\nKB_MCP_SERVICE_ENV=/other/service.env\nEXOMEM_CLOUD_CELL=1\n",
        encoding="utf-8",
    )
    _work_in(monkeypatch, tmp_path)

    cli._load_cwd_dotenv(refuse_conflicts=True)

    assert os.environ["EVERMATTER_BASE_URL"] == "https://memory.example/exported-value"
    assert os.environ[_SENTINEL] == "folder-1"
    assert capsys.readouterr().err == ""
    assert not {"SYNTHETIC_FOREIGN", "HTTPS_PROXY", "EVERMATTER_CLOUD_CELL"} & os.environ.keys()
    assert os.environ["EVERMATTER_SERVICE_ENV"] == service_env

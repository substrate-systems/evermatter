"""`evermatter setup --remote` — the guided remote-connector wizard.

Pure-logic coverage (JWT generation, .env patch/merge, EVERMATTER_BASE_URL
validation, OAuth-field rendering) plus orchestration wiring driven entirely
through injected seams (doctor_fn / load_env_fn / env_path / input_fn /
print_fn) — no test writes a real `.env` or touches the network.

NOT covered here (cannot be exercised headlessly — manual-verify): the live
GitHub OAuth flow and the tunnel probes that `doctor --profile remote --probe`
performs. See the module docstring and docs/remote-quickstart.md.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import agenda_session, env_compat, folder_settings, service_state_binding
from evermatter import remote_setup_wizard as rsw
from evermatter.__main__ import main
from evermatter._hooks import evermatter_local_credentials as credentials


def _read_settings(env_path: Path) -> dict[str, str]:
    """What the service reads from the file: every spelling of a setting folded into its EVERMATTER_ name."""
    return env_compat.dotenv_settings(env_path)[0]


# ============================================================================
# generate_signing_key
# ============================================================================


def test_generate_signing_key_is_urlsafe_and_long() -> None:
    key = rsw.generate_signing_key()
    # secrets.token_urlsafe(48) -> 64 base64url chars.
    assert len(key) >= 64
    assert set(key) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    )


def test_generate_signing_key_is_unique_per_call() -> None:
    assert rsw.generate_signing_key() != rsw.generate_signing_key()


# ============================================================================
# validate_base_url
# ============================================================================


@pytest.mark.parametrize(
    "url",
    ["https://kb.example.com", "https://you.ngrok-free.dev", "http://127.0.0.1:8765"],
)
def test_validate_base_url_accepts_clean_origin(url: str) -> None:
    assert rsw.validate_base_url(url) == url


def test_validate_base_url_trims_whitespace() -> None:
    assert rsw.validate_base_url("  https://kb.example.com  ") == "https://kb.example.com"


def test_validate_base_url_rejects_trailing_slash() -> None:
    with pytest.raises(rsw.BaseUrlError, match="trailing slash"):
        rsw.validate_base_url("https://kb.example.com/")


def test_validate_base_url_rejects_mcp_suffix() -> None:
    with pytest.raises(rsw.BaseUrlError, match="/mcp"):
        rsw.validate_base_url("https://kb.example.com/mcp")


def test_validate_base_url_rejects_empty() -> None:
    with pytest.raises(rsw.BaseUrlError, match="empty"):
        rsw.validate_base_url("   ")


def test_validate_base_url_requires_scheme() -> None:
    with pytest.raises(rsw.BaseUrlError, match="scheme"):
        rsw.validate_base_url("kb.example.com")


# ============================================================================
# connector_url / callback_url
# ============================================================================


def test_connector_and_callback_urls() -> None:
    base = "https://kb.example.com"
    assert rsw.connector_url(base) == "https://kb.example.com/mcp"
    assert rsw.callback_url(base) == "https://kb.example.com/auth/callback"


# ============================================================================
# patch_env
# ============================================================================


def test_patch_env_updates_existing_in_place_and_preserves_others() -> None:
    existing = "OTHER=keep\nEXOMEM_VAULT_PATH=/old\nTAIL=z\n"
    out = rsw.patch_env(existing, {"EVERMATTER_VAULT_PATH": "/new"})
    lines = out.splitlines()
    # order preserved, only the targeted line changed
    assert lines == ["OTHER=keep", "EVERMATTER_VAULT_PATH=/new", "TAIL=z"]


def test_patch_env_appends_new_keys_in_insertion_order() -> None:
    out = rsw.patch_env("A=1\n", {"B": "2", "C": "3"})
    assert out.splitlines() == ["A=1", "B=2", "C=3"]


def test_patch_env_preserves_comments_and_blank_lines() -> None:
    existing = "# header\n\nA=1\n# trailing note\n"
    out = rsw.patch_env(existing, {"B": "2"})
    assert out.splitlines() == ["# header", "", "A=1", "# trailing note", "B=2"]


def test_patch_env_does_not_touch_commented_key_of_same_name() -> None:
    # a commented-out KEY line must not be treated as the live key
    existing = "# EXOMEM_BASE_URL=https://old\n"
    out = rsw.patch_env(existing, {"EVERMATTER_BASE_URL": "https://new"})
    assert out.splitlines() == [
        "# EXOMEM_BASE_URL=https://old",
        "EVERMATTER_BASE_URL=https://new",
    ]


def test_patch_env_empty_input_appends_all() -> None:
    out = rsw.patch_env("", {"A": "1", "B": "2"})
    assert out == "A=1\nB=2\n"


def test_patch_env_writes_the_public_name_and_removes_the_other_spellings() -> None:
    existing = "A=1\nKB_MCP_VAULT_PATH=/older\nEXOMEM_VAULT_PATH=/old\nEVERMATTER_BASE_URL=https://old\n"
    out = rsw.patch_env(
        existing,
        {"EVERMATTER_VAULT_PATH": "/new", "EVERMATTER_BASE_URL": "https://new", "EVERMATTER_PORT": "9000"},
    )
    # The first line of a setting is rewritten in place; its other spellings go; a new key is appended.
    assert out.splitlines() == [
        "A=1",
        "EVERMATTER_VAULT_PATH=/new",
        "EVERMATTER_BASE_URL=https://new",
        "EVERMATTER_PORT=9000",
    ]
    assert rsw.patch_env(existing, {"EVERMATTER_VAULT_PATH": None}) == (
        "A=1\nEVERMATTER_BASE_URL=https://old\n"
    )


def test_patch_env_always_ends_with_single_newline() -> None:
    out = rsw.patch_env("A=1", {"B": "2"})  # existing had no trailing newline
    assert out.endswith("\n") and not out.endswith("\n\n")


# ============================================================================
# render_oauth_fields
# ============================================================================


def test_render_oauth_fields_contains_homepage_and_callback() -> None:
    base = "https://kb.example.com"
    text = rsw.render_oauth_fields(base)
    assert f"Homepage URL                 {base}" in text
    assert f"Authorization callback URL   {base}/auth/callback" in text
    assert "New OAuth App" in text


# ============================================================================
# run_remote_setup — orchestration (injected doctor_fn, no network / real .env)
# ============================================================================


def test_default_env_path_is_service_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert rsw._default_env_path() == tmp_path / ".env"


def _run(env_path: Path, doctor_success: bool = True, **overrides):
    lines: list[str] = []
    doctor_calls: list[dict] = []

    def fake_doctor(**kw):
        doctor_calls.append(kw)
        return SimpleNamespace(success=doctor_success, profile="remote", checks=[])

    kwargs = dict(
        vault="/vault",
        base_url="https://kb.example.com",
        tunnel="ngrok",
        github_client_id="Iv1.abc",
        github_client_secret="secret-xyz",
        github_username="octocat",
        github_user_id="1234",
        yes=True,
        env_path=env_path,
        input_fn=lambda prompt="": pytest.fail(f"unexpected prompt: {prompt}"),
        print_fn=lines.append,
        doctor_fn=fake_doctor,
        load_env_fn=lambda p: None,
    )
    kwargs.update(overrides)
    code = rsw.run_remote_setup(**kwargs)
    return code, "\n".join(lines), doctor_calls


def test_happy_path_writes_env_and_prints_connector(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    code, out, doctor_calls = _run(env_path)
    assert code == 0

    written = _read_settings(env_path)
    assert written["EVERMATTER_VAULT_PATH"] == str(Path("/vault").expanduser())
    assert written["EVERMATTER_BASE_URL"] == "https://kb.example.com"
    assert written["GITHUB_CLIENT_ID"] == "Iv1.abc"
    assert written["GITHUB_CLIENT_SECRET"] == "secret-xyz"
    assert written["EVERMATTER_GITHUB_USERNAME"] == "octocat"
    assert written["EVERMATTER_GITHUB_USER_ID"] == "1234"
    assert len(written["EVERMATTER_JWT_SIGNING_KEY"]) >= 64  # freshly generated

    # doctor ran as the remote gate, with the live probe on
    assert doctor_calls == [{"vault": str(Path("/vault").expanduser()), "profile": "remote", "probe": True}]

    # the exact connector URL + OAuth callback were shown
    assert "https://kb.example.com/mcp" in out
    assert "https://kb.example.com/auth/callback" in out
    # ngrok cap flagged as UNVERIFIED
    assert "UNVERIFIED" in out and "120 req" in out


# ============================================================================
# run_remote_setup — refuses to write secrets into a vault (server-side
# parity: `evermatter.dotenv_guard`, the same guard `server_runtime` applies)
# ============================================================================


def test_refuses_to_write_secrets_at_the_vault_root(vault: Path) -> None:
    """A vault is synced content remote principals can write; secrets must
    never land there just because the operator ran the wizard from inside it."""
    env_path = vault / ".env"

    code, out, doctor_calls = _run(env_path)

    assert code == 2
    assert not env_path.exists()
    assert doctor_calls == []
    assert "inside a vault" in out
    assert str(env_path) in out


@pytest.mark.parametrize("interactive", [False, True])
def test_refuses_secrets_in_a_new_vault_before_initialization(
    tmp_path: Path, interactive: bool
) -> None:
    fresh_vault = tmp_path / "new-vault"
    fresh_vault.mkdir()
    env_path = fresh_vault / ".env"

    code, out, doctor_calls = _run(
        env_path,
        vault=None if interactive else str(fresh_vault),
        yes=not interactive,
        input_fn=lambda _prompt: str(fresh_vault),
    )

    assert code == 2
    assert not env_path.exists()
    assert doctor_calls == []
    assert "inside a vault" in out


def test_refuses_to_write_secrets_in_a_vault_subdirectory(vault: Path) -> None:
    env_path = vault / "Knowledge Base" / ".env"

    code, out, doctor_calls = _run(env_path)

    assert code == 2
    assert not env_path.exists()
    assert doctor_calls == []
    assert "inside a vault" in out


def test_refuses_to_write_secrets_when_the_working_directory_is_a_symlinked_vault(
    vault: Path, tmp_path: Path
) -> None:
    linked_root = tmp_path / "symlinked-service-root"
    linked_root.symlink_to(vault)
    env_path = linked_root / ".env"

    code, out, doctor_calls = _run(env_path)

    assert code == 2
    assert not env_path.exists()
    assert doctor_calls == []
    assert "inside a vault" in out


def test_refuses_to_write_secrets_when_the_env_path_is_a_symlink_into_the_vault(
    vault: Path, tmp_path: Path
) -> None:
    """The working directory is outside the vault, but `--env-path` (or the
    default `<cwd>/.env`) is a symlink whose target lands inside it."""
    planted_dir = vault / "Knowledge Base"
    planted_dir.mkdir(exist_ok=True)
    planted = planted_dir / ".env"
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    env_path = service_root / ".env"
    env_path.symlink_to(planted)

    code, out, doctor_calls = _run(env_path)

    assert code == 2
    assert not planted.exists()
    assert doctor_calls == []
    assert "inside a vault" in out


def test_does_not_write_secrets_when_refused_even_if_a_file_already_existed(
    vault: Path,
) -> None:
    """A refusal must not fall back to silently patching whatever is already
    there -- the wizard writes nothing at all."""
    env_path = vault / ".env"
    original = "EVERMATTER_BASE_URL=https://pre-existing.example.com\n"
    env_path.write_text(original, encoding="utf-8")

    code, _, _ = _run(env_path)

    assert code == 2
    assert env_path.read_text(encoding="utf-8") == original


def test_existing_signing_key_is_preserved(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "EVERMATTER_JWT_SIGNING_KEY=keep-this-stable-key\nUNRELATED=x\n", encoding="utf-8"
    )
    code, out, _ = _run(env_path)
    assert code == 0
    written = _read_settings(env_path)
    assert written["EVERMATTER_JWT_SIGNING_KEY"] == "keep-this-stable-key"
    assert written["UNRELATED"] == "x"  # unrelated key preserved
    assert "[skipped: already set" in out


def test_remote_setup_over_an_exomem_file_leaves_each_setting_under_one_name(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        "EXOMEM_VAULT_PATH=/old\nEXOMEM_BASE_URL=https://old.example.com\n"
        "KB_MCP_GITHUB_USERNAME=old-login\nEXOMEM_JWT_SIGNING_KEY=keep-this-stable-key\n",
        encoding="utf-8",
    )

    code, _, _ = _run(env_path, base_url="https://new.example.com")

    assert code == 0
    written = env_compat.settings_in(env_path.read_text(encoding="utf-8"))
    assert written["EVERMATTER_VAULT_PATH"] == str(Path("/vault").expanduser())
    assert written["EVERMATTER_BASE_URL"] == "https://new.example.com"
    assert written["EVERMATTER_GITHUB_USERNAME"] == "octocat"
    # The kept signing key is rewritten too, so it is the same value under the public name.
    assert written["EVERMATTER_JWT_SIGNING_KEY"] == "keep-this-stable-key"
    for rewritten in ("VAULT_PATH", "BASE_URL", "GITHUB_USERNAME", "JWT_SIGNING_KEY"):
        assert f"EXOMEM_{rewritten}" not in written
        assert f"KB_MCP_{rewritten}" not in written


def test_an_evermatter_signing_key_is_preserved_not_rotated(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("EVERMATTER_JWT_SIGNING_KEY=keep-this-stable-key\n", encoding="utf-8")
    code, out, _ = _run(env_path)
    assert code == 0
    written = _read_settings(env_path)
    assert written["EVERMATTER_JWT_SIGNING_KEY"] == "keep-this-stable-key"
    assert "[skipped: already set" in out


def test_existing_github_user_id_is_preserved_without_network(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("EVERMATTER_GITHUB_USER_ID=1234\n", encoding="utf-8")

    calls: list[str] = []

    def resolver(username: str):
        calls.append(username)
        return {"id": 1234, "login": "octocat"}

    code, _, _ = _run(
        env_path,
        github_user_id=None,
        github_user_resolver=resolver,
    )

    assert code == 0
    assert calls == ["octocat"]
    assert _read_settings(env_path)["EVERMATTER_GITHUB_USER_ID"] == "1234"


def test_existing_id_rejects_changed_login_resolving_to_another_account(
    tmp_path: Path,
) -> None:
    env_path = tmp_path / ".env"
    original = "EVERMATTER_GITHUB_USERNAME=old-login\nEVERMATTER_GITHUB_USER_ID=1234\n"
    env_path.write_text(original, encoding="utf-8")

    code, output, doctor_calls = _run(
        env_path,
        github_username="new-login",
        github_user_id=None,
        github_user_resolver=lambda _username: {"id": 9999, "login": "new-login"},
    )

    assert code == 2
    assert "identity" in output.lower()
    assert doctor_calls == []
    assert env_path.read_text() == original


def test_existing_id_accepts_online_resolution_of_same_account(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("EVERMATTER_GITHUB_USER_ID=1234\n", encoding="utf-8")

    code, _, _ = _run(
        env_path,
        github_user_id=None,
        github_user_resolver=lambda _username: {"id": 1234, "login": "OctoCat"},
    )

    assert code == 0
    values = _read_settings(env_path)
    assert values["EVERMATTER_GITHUB_USER_ID"] == "1234"
    assert values["EVERMATTER_GITHUB_USERNAME"] == "octocat"


def test_setup_resolves_numeric_id_and_requires_normalized_login_match(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    calls: list[str] = []

    def resolver(username: str):
        calls.append(username)
        return {"id": 1234, "login": "OctoCat"}

    code, _, _ = _run(
        env_path,
        github_user_id=None,
        github_user_resolver=resolver,
    )

    assert code == 0
    assert calls == ["octocat"]
    assert _read_settings(env_path)["EVERMATTER_GITHUB_USER_ID"] == "1234"


@pytest.mark.parametrize(
    ("github_user_id", "resolver_result"),
    [
        ("0", None),
        ("not-a-number", None),
        (None, {"id": 1234, "login": "someone-else"}),
        (None, {"id": None, "login": "octocat"}),
    ],
)
def test_invalid_or_mismatched_github_identity_fails_before_write(
    tmp_path: Path, github_user_id, resolver_result
) -> None:
    env_path = tmp_path / ".env"
    code, _, doctor_calls = _run(
        env_path,
        github_user_id=github_user_id,
        github_user_resolver=lambda _username: resolver_result,
    )

    assert code == 2
    assert doctor_calls == []
    assert not env_path.exists()


@pytest.mark.parametrize(
    ("credential", "storage", "expected"),
    [
        ("EVERMATTER_WRITER_LEASE_TOKEN=writer-only", "http://127.0.0.1", "writer-only"),
        ("EVERMATTER_OAUTH_STORAGE_TOKEN=oauth-only", "http://127.0.0.1:80/.", "oauth-only"),
        ("", "http://127.0.0.1", None),
    ],
)
def test_ha_setup_preserves_or_generates_one_matching_storage_credential(
    tmp_path: Path, credential: str, storage: str, expected: str | None
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        f"{credential}\n"
        "EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host\n"
        "EVERMATTER_WRITER_LEASE_URL=http://127.0.0.1\n"
        "EVERMATTER_WRITER_LEASE_VAULT_ID=main\n"
        "EVERMATTER_WRITER_LEASE_REPLICA_ID=replica-a\n"
        f"EVERMATTER_OAUTH_STORAGE_URL={storage}\n"
        "EVERMATTER_OAUTH_STORAGE_NAMESPACE=main\n",
        encoding="utf-8",
    )

    code, output, _ = _run(env_path)

    assert code == 0
    values = _read_settings(env_path)
    assert values["EVERMATTER_WRITER_LEASE_TOKEN"]
    assert values["EVERMATTER_WRITER_LEASE_TOKEN"] == values["EVERMATTER_OAUTH_STORAGE_TOKEN"]
    assert values["EVERMATTER_WRITER_LEASE_TOKEN"] == values["EVERMATTER_LEASE_COORDINATOR_TOKEN"]
    if expected is not None:
        assert values["EVERMATTER_WRITER_LEASE_TOKEN"] == expected
    assert values["EVERMATTER_WRITER_LEASE_TOKEN"] not in output


@pytest.mark.parametrize(("suffix", "storage"), [("", "separate"), ("", ""), ("?query", "separate"), ("#", "separate")])
def test_split_storage_never_receives_the_local_lease_token(tmp_path: Path, suffix: str, storage: str) -> None:
    env_path = tmp_path / ".env"
    original = (
        "EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host\nEVERMATTER_WRITER_LEASE_URL=http://127.0.0.1:8000\n"
        "EVERMATTER_WRITER_LEASE_VAULT_ID=main\n"
        "EVERMATTER_WRITER_LEASE_REPLICA_ID=local\n"
        f"EVERMATTER_OAUTH_STORAGE_URL=https://state.example.org{suffix}\n"
        "EVERMATTER_WRITER_LEASE_TOKEN=local-only\n"
        f"EVERMATTER_OAUTH_STORAGE_TOKEN={storage}\n"
    )
    env_path.write_text(original, encoding="utf-8")

    code, _, _ = _run(env_path)

    if suffix or not storage:
        assert code == 2
        assert env_path.read_text() == original
        return
    assert code == 0
    values = _read_settings(env_path)
    assert values["EVERMATTER_WRITER_LEASE_TOKEN"] == values["EVERMATTER_LEASE_COORDINATOR_TOKEN"] == "local-only"
    assert values["EVERMATTER_OAUTH_STORAGE_TOKEN"] == storage


@pytest.mark.parametrize("topology", ["", "single-host"])
def test_setup_leaves_unsupported_writer_settings_unchanged(tmp_path: Path, topology: str) -> None:
    env_path = tmp_path / ".env"
    original = (
        f"EVERMATTER_WRITER_LEASE_TOPOLOGY={topology}\n"
        "EVERMATTER_WRITER_LEASE_URL=http://127.0.0.1/prefix\n"
    )
    env_path.write_text(original, encoding="utf-8")
    code, _, checks = _run(env_path)
    assert code == 2 and not checks
    assert env_path.read_text() == original


def test_ha_setup_conflicting_credentials_fail_before_any_write(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    original = (
        "EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host\nEVERMATTER_WRITER_LEASE_URL=http://127.0.0.1\n"
        "EVERMATTER_WRITER_LEASE_VAULT_ID=main\n"
        "EVERMATTER_WRITER_LEASE_REPLICA_ID=replica-a\n"
        "EVERMATTER_OAUTH_STORAGE_URL=http://127.0.0.1\n"
        "EVERMATTER_OAUTH_STORAGE_NAMESPACE=main\n"
        "EVERMATTER_WRITER_LEASE_TOKEN=one\n"
        "EVERMATTER_OAUTH_STORAGE_TOKEN=two\n"
    )
    env_path.write_text(original, encoding="utf-8")

    code, output, doctor_calls = _run(env_path)

    assert code == 2
    assert "conflict" in output.lower()
    assert doctor_calls == []
    assert env_path.read_text() == original


def test_ha_setup_requires_shared_session_namespace_before_write(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    existing = "EVERMATTER_WRITER_LEASE_URL=https://c\nEVERMATTER_OAUTH_STORAGE_URL=https://c\n"
    env_path.write_text(existing, encoding="utf-8")

    code, output, doctor_calls = _run(env_path)

    assert code == 2
    assert "shared session storage" in output
    assert doctor_calls == []
    assert env_path.read_text() == existing


@pytest.mark.parametrize(
    "existing",
    [
        (
            "EVERMATTER_WRITER_LEASE_URL=https://c\n"
            "EVERMATTER_OAUTH_STORAGE_URL=https://c\n"
            "EVERMATTER_OAUTH_STORAGE_NAMESPACE=main\n"
        ),
        (
            "EVERMATTER_WRITER_LEASE_URL=https://c\n"
            "EVERMATTER_WRITER_LEASE_VAULT_ID=main\n"
            "EVERMATTER_OAUTH_STORAGE_URL=https://c\n"
        ),
    ],
)
def test_ha_setup_requires_complete_writer_topology_before_write(
    tmp_path: Path, existing: str
) -> None:
    env_path = tmp_path / ".env"
    original = existing.encode()
    env_path.write_bytes(original)

    code, output, doctor_calls = _run(env_path)

    assert code == 2
    assert "shared session storage" in output
    assert doctor_calls == []
    assert env_path.read_bytes() == original


@pytest.mark.parametrize(
    "existing",
    [
        "EVERMATTER_OAUTH_STORAGE_TOKEN=token-only\n",
        "EVERMATTER_OAUTH_STORAGE_NAMESPACE=namespace-only\n",
    ],
)
def test_partial_ha_signal_fails_before_writing_env(
    tmp_path: Path, existing: str
) -> None:
    env_path = tmp_path / ".env"
    original = existing.encode()
    env_path.write_bytes(original)

    code, output, doctor_calls = _run(env_path)

    assert code == 2
    assert "shared session storage" in output
    assert doctor_calls == []
    assert env_path.read_bytes() == original


def test_interactive_existing_client_secret_is_preserved_without_rendering_it(
    tmp_path: Path,
) -> None:
    env_path = tmp_path / ".env"
    secret = "existing-super-secret"
    env_path.write_text(f"GITHUB_CLIENT_SECRET={secret}\n", encoding="utf-8")
    prompts: list[str] = []
    output: list[str] = []

    def input_fn(prompt: str = "") -> str:
        prompts.append(prompt)
        return ""

    code = rsw.run_remote_setup(
        vault="/vault",
        base_url="https://kb.example.com",
        tunnel="ngrok",
        github_client_id="client-id",
        github_client_secret=None,
        github_username="octocat",
        github_user_id="1234",
        yes=False,
        probe=False,
        env_path=env_path,
        input_fn=input_fn,
        print_fn=output.append,
        doctor_fn=lambda **_kwargs: SimpleNamespace(success=True),
        load_env_fn=lambda _path: None,
    )

    assert code == 0
    assert _read_settings(env_path)["GITHUB_CLIENT_SECRET"] == secret
    assert secret not in "\n".join(prompts + output)
    assert any("keep existing" in prompt.lower() for prompt in prompts)


def test_doctor_failure_is_a_hard_gate(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    code, out, _ = _run(env_path, doctor_success=False)
    assert code == 1
    # .env is still written (so the user can fix + rerun), but the connector
    # URL is NOT presented as ready
    assert env_path.exists()
    assert "https://kb.example.com/mcp" not in out
    assert "[failed" in out


def test_no_probe_flag_passes_through(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    _, out, doctor_calls = _run(env_path, probe=False)
    assert doctor_calls[0]["probe"] is False
    assert "offline" in out


def test_yes_mode_rejects_bad_base_url_before_writing(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    code, out, doctor_calls = _run(env_path, base_url="https://kb.example.com/mcp")
    assert code == 2
    assert doctor_calls == []  # never reached the gate
    assert not env_path.exists()  # nothing written


# ============================================================================
# dispatch + arg validation via `evermatter setup --remote`
# ============================================================================


def test_setup_remote_dispatches_from_main(monkeypatch: pytest.MonkeyPatch) -> None:
    called: dict = {}
    monkeypatch.setattr(rsw, "run_remote_setup", lambda **kw: called.update(kw) or 0)
    code = main([
        "setup", "--remote",
        "--vault", "/v", "--base-url", "https://kb.example.com",
        "--tunnel", "cloudflare",
        "--github-client-id", "id", "--github-client-secret", "sec",
        "--github-username", "octocat", "--yes",
        "--github-user-id", "1234",
    ])
    assert code == 0
    assert called["base_url"] == "https://kb.example.com"
    assert called["tunnel"] == "cloudflare"
    assert called["probe"] is True
    assert called["github_user_id"] == "1234"


def test_setup_remote_yes_without_required_flags_is_usage_error() -> None:
    with pytest.raises(SystemExit) as e:
        main(["setup", "--remote", "--yes", "--vault", "/v"])
    assert e.value.code == 2


# ============================================================================
# the remote owner binding (EVERMATTER_OWNER_OAUTH_SUBJECT)
# ============================================================================

OWNER_KEY = "EVERMATTER_OWNER_OAUTH_SUBJECT"


def test_patch_env_none_removes_a_key_and_keeps_the_rest() -> None:
    text = "A=1\n# note\nEVERMATTER_OWNER_OAUTH_SUBJECT=github:1234\nB=2\n"
    assert rsw.patch_env(text, {OWNER_KEY: None}) == "A=1\n# note\nB=2\n"
    assert rsw.patch_env("A=1\n", {OWNER_KEY: None}) == "A=1\n"


def test_patch_env_none_removes_the_owner_binding_under_every_prefix() -> None:
    """A binding left under an alias prefix would bring the removed owner back."""
    text = "EVERMATTER_OWNER_OAUTH_SUBJECT=github:1\nKB_MCP_OWNER_OAUTH_SUBJECT=github:2\nB=2\n"
    assert rsw.patch_env(text, {OWNER_KEY: None}) == "B=2\n"


def test_patch_env_none_removes_a_key_that_has_no_exomem_prefix() -> None:
    assert rsw.patch_env("GITHUB_CLIENT_ID=abc\nB=2\n", {"GITHUB_CLIENT_ID": None}) == "B=2\n"


def test_yes_without_a_flag_writes_no_binding(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    code, _, _ = _run(env_path)
    assert code == 0
    assert OWNER_KEY not in _read_settings(env_path)


def test_yes_without_a_flag_leaves_an_existing_binding_alone(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(f"{OWNER_KEY}=github:1234\n", encoding="utf-8")
    code, _, _ = _run(env_path)
    assert code == 0
    assert _read_settings(env_path)[OWNER_KEY] == "github:1234"


def test_remote_owner_flag_binds_the_resolved_id(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    code, out, _ = _run(env_path, remote_owner=True)
    assert code == 0
    assert _read_settings(env_path)[OWNER_KEY] == "github:1234"
    assert "remote_owner" in out


def test_no_remote_owner_flag_removes_the_binding(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(f"KEEP=1\n{OWNER_KEY}=github:1234\n", encoding="utf-8")
    code, _, _ = _run(env_path, remote_owner=False)
    assert code == 0
    written = _read_settings(env_path)
    assert OWNER_KEY not in written
    assert written["KEEP"] == "1"


@pytest.mark.parametrize(
    ("answer", "bound"), [("", True), ("y", True), ("Yes", True), ("n", False), ("no", False)]
)
def test_interactive_setup_asks_whether_the_account_is_the_owner(
    tmp_path: Path, answer: str, bound: bool
) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(
        f"GITHUB_CLIENT_SECRET=kept\n{OWNER_KEY}=github:1234\n", encoding="utf-8"
    )
    prompts: list[str] = []

    def input_fn(prompt: str = "") -> str:
        prompts.append(prompt)
        return answer if "owner" in prompt else ""

    code, _, _ = _run(env_path, yes=False, probe=False, input_fn=input_fn)
    assert code == 0
    owner_prompts = [prompt for prompt in prompts if "owner" in prompt]
    assert len(owner_prompts) == 1
    assert "octocat" in owner_prompts[0]
    assert "act as you, the owner" in owner_prompts[0]
    assert "[Y/n]" in owner_prompts[0]
    written = _read_settings(env_path)
    assert (written.get(OWNER_KEY) == "github:1234") is bound
    assert (OWNER_KEY in written) is bound


_OWNER_FLAG_BASE = [
    "setup", "--remote",
    "--vault", "/v", "--base-url", "https://kb.example.com",
    "--tunnel", "cloudflare",
    "--github-client-id", "id", "--github-client-secret", "sec",
    "--github-username", "octocat", "--yes",
]


@pytest.mark.parametrize(
    ("extra", "expected"),
    [([], None), (["--remote-owner"], True), (["--no-remote-owner"], False)],
)
def test_setup_remote_dispatches_the_owner_flags(
    monkeypatch: pytest.MonkeyPatch, extra: list[str], expected: bool | None
) -> None:
    called: dict = {}
    monkeypatch.setattr(rsw, "run_remote_setup", lambda **kw: called.update(kw) or 0)
    assert main([*_OWNER_FLAG_BASE, *extra]) == 0
    assert called["remote_owner"] is expected


def test_setup_remote_owner_flags_are_exclusive() -> None:
    with pytest.raises(SystemExit) as e:
        main([*_OWNER_FLAG_BASE, "--remote-owner", "--no-remote-owner"])
    assert e.value.code == 2


@pytest.mark.parametrize("line", [
    'EVERMATTER_GITHUB_USER_ID="1234" # the owner', "export EVERMATTER_GITHUB_USER_ID='1234'", "EXOMEM_GITHUB_USER_ID=1234 # the owner",
])
def test_an_existing_answer_is_what_the_server_reads(tmp_path: Path, line: str) -> None:
    """Quotes, a comment and `export` belong to the line, not to the answer."""
    env_path = tmp_path / ".env"
    env_path.write_text(f"{line}\n", encoding="utf-8")
    code, said, _ = _run(env_path)
    assert code == 0, said
    assert env_compat.settings_in(env_path.read_text(encoding="utf-8"))["EVERMATTER_GITHUB_USER_ID"] == "1234"


def test_a_name_without_a_value_is_no_answer_and_no_difference(tmp_path: Path) -> None:
    """The server reads no setting there, so the wizard makes a key and the file may keep the line."""
    env_path = tmp_path / ".env"
    kept = "EVERMATTER_JWT_SIGNING_KEY\nexport EXOMEM_GITHUB_USER_ID\nEVERMATTER_PORT\n"
    env_path.write_text(kept, encoding="utf-8")
    code, said, _ = _run(env_path)
    assert code == 0, said
    written = _read_settings(env_path)
    assert len(written["EVERMATTER_JWT_SIGNING_KEY"]) >= 64 and written["EVERMATTER_GITHUB_USER_ID"] == "1234"
    assert "EVERMATTER_PORT" not in written and env_path.read_text(encoding="utf-8").startswith(kept)


@pytest.mark.parametrize("text, name", [
    ('A="\nEVERMATTER_VAULT_PATH=a"\nB="\nEVERMATTER_REST_API_KEY=text\n"\n', "EVERMATTER_REST_API_KEY"),
    ('A="\nEVERMATTER_JWT_SIGNING_KEY=text\n"\n', "EVERMATTER_JWT_SIGNING_KEY"),
    ("EVERMATTER_BASE_URL=https://old.example\nevermatter_base_url=https://older.example\n", "EVERMATTER_BASE_URL"),
    ("EVERMATTER_BASE_URL=https://old.example\nEVERMATTER_BASE_URL\n", "EVERMATTER_BASE_URL"),
    ('EXOMEM_JWT_SIGNING_KEY="synthetic #key"\n', "EVERMATTER_JWT_SIGNING_KEY"),
], ids=["quotes change places", "own name in a quote", "lower case after it", "no value after it", "a rewritten line needs quotes"])
def test_a_file_that_the_server_would_misread_after_the_setup_stays_as_it_was(tmp_path: Path, text: str, name: str) -> None:
    """In a folder that counts: the old settings with this setup's updates, or nothing is written."""
    env_path = tmp_path / ".env"
    env_path.write_text(text, encoding="utf-8")
    code, said, doctor_calls = _run(env_path)
    assert code == 2 and env_path.read_text(encoding="utf-8") == text and doctor_calls == [], said
    assert "No changes were written" in said and str(env_path) in said and name in said
    assert "synthetic #key" not in said


@pytest.mark.parametrize("line", [
    'EVERMATTER_JWT_SIGNING_KEY="synthetic #key"', "export EVERMATTER_JWT_SIGNING_KEY=' led by a space' # a note",
    "EVERMATTER_JWT_SIGNING_KEY='an \"inner\" quote'", "EVERMATTER_JWT_SIGNING_KEY=a${HOME}b", 'GITHUB_CLIENT_SECRET="a #b"',
    "EVERMATTER_VAULT_PATH=${HOME}/kept/",
])
def test_a_line_that_already_gives_the_answer_stays_as_it_is(tmp_path: Path, monkeypatch, line: str) -> None:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    env_path = tmp_path / ".env"
    env_path.write_text(f"{line}\n", encoding="utf-8")
    before = env_compat.dotenv_settings(env_path)[0]
    [(name, value)] = before.items()
    answers = {"EVERMATTER_VAULT_PATH": {"vault": None}, "GITHUB_CLIENT_SECRET": {"github_client_secret": None}}.get(name, {})
    code, said, [call] = _run(env_path, yes=False, input_fn=lambda prompt="": "", load_env_fn=rsw._load_env, **answers)
    assert code == 0, said
    assert env_path.read_text(encoding="utf-8").splitlines()[0] == line
    assert env_compat.dotenv_settings(env_path)[0][name] == value
    if name == "EVERMATTER_VAULT_PATH":
        assert call["vault"] == value  # the check looks at the vault that the server uses


@pytest.mark.parametrize("name", ["GITHUB_CLIENT_SECRET", "EVERMATTER_JWT_SIGNING_KEY", "EVERMATTER_VAULT_PATH"])
def test_an_answer_that_the_server_would_expand_is_not_written(tmp_path: Path, monkeypatch, name: str) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "vault"))
    folder = tmp_path / "vault" / "newnotes"
    folder.mkdir(parents=True)
    given = {"GITHUB_CLIENT_SECRET": {"github_client_secret": "a${HOME}b"}, "EVERMATTER_VAULT_PATH": {"vault": "${HOME}/newnotes"}}
    if name not in given:
        monkeypatch.setenv(name, "a${HOME}b")
    code, said, doctor_calls = _run(folder / ".env", **given.get(name, {}))
    assert code == 2 and doctor_calls == [] and not (folder / ".env").exists(), said
    assert name in said.splitlines()[-1] and "without it. No changes were written." in said and "a${HOME}b" not in said


@pytest.mark.skipif(os.name == "nt", reason="POSIX file rights")
@pytest.mark.parametrize("exists", [False, True])
def test_a_file_of_secrets_is_its_owners_alone_or_the_person_is_told(tmp_path: Path, monkeypatch, exists: bool) -> None:
    """A new file is private from the start; rights that cannot be taken back are named."""
    env_path = tmp_path / ".env"
    if exists:
        env_path.write_text("OTHER=1\n", encoding="utf-8")
        env_path.chmod(0o644)

    def refuse(*_args, **_kwargs):
        raise PermissionError("synthetic")

    before = os.umask(0)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "fchmod", refuse if exists else lambda *_args, **_kwargs: None)
            code, said, _ = _run(env_path)
    finally:
        os.umask(before)
    assert code == 0 and stat.S_IMODE(env_path.stat().st_mode) == (0o644 if exists else 0o600)
    assert (f"other users of this computer may read {env_path}" in said) is exists, said
    assert _run(env_path)[0] == 0 and stat.S_IMODE(env_path.stat().st_mode) == 0o600


def test_a_text_that_cannot_be_stored_leaves_the_file_as_it_was(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("OTHER=1\n", encoding="utf-8")
    with pytest.raises(UnicodeEncodeError):
        rsw.write_env(env_path, "A=\udcff\n")
    assert env_path.read_text(encoding="utf-8") == "OTHER=1\n"


@pytest.mark.parametrize("writer", ["setup", "script"])
@pytest.mark.parametrize("text, name", [
    ("EXOMEM_VAULT_PATH=/synthetic/vault\nEVERMATTER_STATE_ROOT=${EXOMEM_VAULT_PATH}/state\n", "EVERMATTER_STATE_ROOT"),
    ('EVERMATTER_VAULT_PATH=/old\nOTHER_TEXT="first\nEVERMATTER_VAULT_PATH=x\nlast"\n', "the setting on line 2"),
], ids=["a line that uses a renamed one", "a line inside another program's value"])
def test_a_setting_that_the_writer_does_not_own_keeps_its_value(tmp_path: Path, monkeypatch, writer, text, name) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(text, encoding="utf-8")
    if writer == "setup":
        code, said, _ = _run(env_path)
        assert code == 2, said
    else:
        said = _ended(_script("set-env.py", env_path, monkeypatch, "EVERMATTER_VAULT_PATH", "/synthetic/vault").main)[1]
    assert env_path.read_text(encoding="utf-8") == text
    assert f"would not set {name} as intended" in said and "No changes were written." in said, said


_HIDDEN = [
    ('EVERMATTER_VAULT_PATH="/v\nEVERMATTER_JWT_SIGNING_KEY="hidden"\n', "setup", "1 and 2"),
    ('EVERMATTER_PORT="1\nEVERMATTER_GITHUB_USER_ID="41"\n', "setup", "2"),
    ('OTHER="1\nGITHUB_CLIENT_SECRET="hidden"\n', "setup", "2"),
    ('EVERMATTER_HOST="127.0.0.1\nEXOMEM_REST_API_KEY="hidden"\n', "set-rest-key.py", "2"),
    ('EVERMATTER_UPLOAD_TOKEN="hidden\n', "set-upload-token.py", "1"),
    ('EVERMATTER_HOST="127.0.0.1\nEVERMATTER_PORT="8080"\n', "set-env.py", "2"),
]


@pytest.mark.parametrize("text, writer, lines", _HIDDEN, ids=[
    "signing key", "pinned account", "sign-in secret", "REST key", "upload token", "any setting"])
def test_a_setting_that_a_broken_quote_hides_is_never_replaced(tmp_path: Path, monkeypatch, text, writer, lines) -> None:
    """The reader drops the line of a broken quote and often the next, so the setting there looks unset."""
    env_path = tmp_path / ".env"
    env_path.write_text(text, encoding="utf-8")
    if writer == "setup":
        code, said, _ = _run(env_path)
        assert code == 2, said
    else:
        argv = ("EVERMATTER_PORT", "9090") if writer == "set-env.py" else ()
        said = _ended(_script(writer, env_path, monkeypatch, *argv).main)[1]
    assert env_path.read_text(encoding="utf-8") == text
    assert f"line {lines} of {env_path}" in said and "No changes were written." in said and "hidden" not in said, said


def test_a_broken_line_that_hides_no_setting_of_this_command_stops_nothing(tmp_path: Path) -> None:
    text = "OTHER='an open quote\nEVERMATTER_VAULT_PATH=/old\n"
    patched, refused = rsw.merged_env(tmp_path / ".env", text, {"EVERMATTER_VAULT_PATH": "/new"})
    assert refused is None and patched == "OTHER='an open quote\nEVERMATTER_VAULT_PATH=/new\n"


@pytest.mark.parametrize("text", [
    'NOTE="example:\nEVERMATTER_BASE_URL=https://x\n"\nEVERMATTER_BASE_URL=https://kb.example.com\n',
    'EVERMATTER_BASE_URL="broken\nOTHER=1\nEVERMATTER_BASE_URL=https://kb.example.com\n',
], ids=["text inside another value", "broken line of the same setting"])
def test_an_answer_that_the_file_already_gives_is_not_refused_for_a_line_that_stays(tmp_path: Path, text) -> None:
    """The check is for lines that would be replaced, and an unchanged answer replaces none."""
    unchanged = {"EVERMATTER_BASE_URL": "https://kb.example.com"}
    assert rsw.merged_env(tmp_path / ".env", text, unchanged) == (text, None)
    assert "line " in (rsw.merged_env(tmp_path / ".env", text, {"EVERMATTER_BASE_URL": "https://new.example.com"})[1] or "")


_PIECE = "c3ludGhldGljLXBpZWNlLW9mLWEta2V5="


@pytest.mark.parametrize("text, key, value, line", [
    (f'EVERMATTER_JWT_SIGNING_KEY="first\n{_PIECE}\nlast"\n', "EVERMATTER_JWT_SIGNING_KEY", "synthetic", None),
    (f'GITHUB_CLIENT_SECRET="first\n{_PIECE}\nlast"\n', "GITHUB_CLIENT_SECRET", "synthetic", None),
    (f'# a note\n\nOTHER_KEY="first\n{_PIECE}\nlast\n', "EVERMATTER_REST_API_KEY", 'synthetic"', 4),
], ids=["our key", "the sign-in secret", "another program's open quote"])
def test_a_refusal_never_prints_a_piece_of_a_value(tmp_path: Path, text, key, value, line) -> None:
    said = rsw.merged_env(tmp_path / ".env", text, {key: value})[1]
    assert said is not None and _PIECE.rstrip("=") not in said and "last" not in said, said
    assert key in said or f"line {line}" in said, said


def test_a_setting_with_a_short_name_brings_no_other_name_into_a_refusal() -> None:
    assert env_compat.settings_in("U=1\nUNRELATED=2\nEVERMATTER_PORT=3\n", "U") == {"U": "1", "EVERMATTER_PORT": "3"}


def test_a_prompt_offers_no_answer_that_took_in_the_next_line() -> None:
    asked: list[str] = []
    text = 'EVERMATTER_GITHUB_USERNAME="octocat\nGITHUB_CLIENT_SECRET=synthetic\nOTHER=a"\n'
    default = env_compat.settings_in(text)["EVERMATTER_GITHUB_USERNAME"]
    assert "synthetic" in default
    assert rsw._ask(lambda prompt: asked.append(prompt) or "", "GitHub username", default) == ""
    assert asked == ["GitHub username: "]


@pytest.mark.parametrize("path", ["/v/\u66f8\u3000\u985e", "/v/a\u00a0b", "/v/a\u202fb", "/v/\u0645\u06cc\u200c\u062e", "/v/\U0001f468\u200d\U0001f4bb"])
def test_a_prompt_keeps_every_path_that_a_folder_can_have(path) -> None:
    assert rsw._ask(lambda _prompt: "", "Vault folder", path) == path


def test_doctor_does_not_show_an_address_that_took_in_the_next_line(monkeypatch) -> None:
    from evermatter import doctor

    for name in ("_check_probe_local", "_check_probe_traffic", "_check_probe_identity_proof"):
        monkeypatch.setattr(doctor, name, lambda: None)
    monkeypatch.setenv("EVERMATTER_HOST", "127.0.0.1\nEVERMATTER_REST_API_KEY=synthetic")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://kb.example.com\nEVERMATTER_REST_API_KEY=synthetic")
    said = repr([*doctor._check_remote_env(), *doctor._check_remote_probes()])
    assert "synthetic" not in said and said.count("EVERMATTER_BASE_URL holds a line break") == 2
    assert "EVERMATTER_HOST holds a line break" in said


def test_doctor_does_not_show_a_vault_path_that_took_in_the_next_line(monkeypatch) -> None:
    from evermatter import doctor

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", "/vault\nEVERMATTER_REST_API_KEY=synthetic")
    path, check = doctor._resolve_vault(None)
    assert path is None and "synthetic" not in repr(check) and "quotes" in repr(check)


def test_a_file_that_appears_meanwhile_is_left_alone_with_a_way_out(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("OTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(os.path, "lexists", lambda _path: False)
    with pytest.raises(rsw.NotWrittenError, match="Run it again"):
        rsw.write_env(env_path, "A=1\n")
    assert env_path.read_text(encoding="utf-8") == "OTHER=1\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file owners")
def test_a_file_exchanged_after_the_look_is_judged_when_it_is_open(tmp_path: Path, monkeypatch) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("OTHER=1\n", encoding="utf-8")
    mine, asked = os.geteuid(), []
    monkeypatch.setattr(os, "geteuid", lambda: asked.append(1) or (mine if len(asked) == 1 else mine + 1))
    with pytest.raises(rsw.NotWrittenError):
        rsw.write_env(env_path, "A=1\n")
    assert len(asked) == 2 and env_path.read_text(encoding="utf-8") == "OTHER=1\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file owners")
@pytest.mark.parametrize("writer", ["setup", "script"])
def test_no_secret_goes_into_a_file_of_another_user(tmp_path: Path, monkeypatch, writer) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text("OTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(os, "geteuid", lambda: env_path.stat().st_uid + 1)
    if writer == "setup":
        code, said, doctor_calls = _run(env_path)
        assert code == 2 and doctor_calls == [], said
    else:
        said = _ended(_script("set-rest-key.py", env_path, monkeypatch).main)[1]
    assert env_path.read_text(encoding="utf-8") == "OTHER=1\n"
    assert f"{env_path} belongs to another user" in said and "No changes were written." in said, said


@pytest.mark.parametrize("after", [
    "synthetic # a note", '"synthetic" # a note', '"a\\tb"', "'it' # is \\ it", '"a\\\\b\\tc \\" d"'])
def test_the_advice_for_a_key_line_keeps_the_key_that_the_service_has(tmp_path: Path, monkeypatch, after: str) -> None:
    """Another key would end every session of the service."""
    monkeypatch.setattr(os, "environ", os.environ.copy())
    os.environ.pop("EVERMATTER_JWT_SIGNING_KEY", None)
    path = tmp_path / "service.env"
    path.write_text(f"EVERMATTER_JWT_SIGNING_KEY={after}\n", encoding="utf-8")
    kept = env_compat.service_file_settings(path.read_text(encoding="utf-8"))
    name, _, said = _read_a_setting("agenda key", path, monkeypatch)
    for advice in ("the quotes hold everything that stands after = now, except quotes around the whole of it",
                   'with a \\ before each \\ and each " inside', "a line with export sets nothing for the service"):
        assert advice in said, said
    quoted = after[0] == after[-1] == '"'
    whole = after[1:-1] if quoted else after
    escaped = re.sub(r'\\[\\"]|[\\"]' if quoted else r'[\\"]', lambda m: m[0] if len(m[0]) == 2 else "\\" + m[0], whole)
    path.write_text(f'{name}="{escaped}"\n', encoding="utf-8")
    assert env_compat.service_file_settings(path.read_text(encoding="utf-8")) == kept
    assert env_compat.dotenv_settings(path)[0] == kept


def _script(name: str, env_path: Path, monkeypatch, *argv: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location("env_helper", Path(__file__).resolve().parents[1] / "scripts" / name)
    assert spec is not None and spec.loader is not None
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    monkeypatch.setattr(helper, "ENV", env_path)
    monkeypatch.setattr("sys.argv", [name, *argv])
    return helper


def _ended(call) -> tuple[object, str]:
    """What `call` returned, and the message it stopped with."""
    try:
        return call(), ""
    except SystemExit as stopped:
        return None, str(stopped)


def _write_a_setting(party: str, value: str, env_path: Path, monkeypatch) -> tuple[str, str]:
    """Let one writer store `value`: the setting it wrote and what it said when it stopped."""
    if party == "setup":
        code, said, _ = _run(env_path, github_client_secret=value)
        return "GITHUB_CLIENT_SECRET", said if code else ""
    if party == "set-env.py":
        return "SYNTHETIC_TOKEN", _ended(_script(party, env_path, monkeypatch, "SYNTHETIC_TOKEN", value).main)[1]
    if party in ("set-rest-key.py", "set-upload-token.py"):
        helper = _script(party, env_path, monkeypatch)
        monkeypatch.setattr(helper.secrets, "token_hex", lambda _size: value)
        return helper.KEY, _ended(helper.main)[1]
    binding = service_state_binding.read_env_file(env_path, "Linux")
    service_state_binding.write(binding, value)
    return service_state_binding.EMITTED, ""


def _read_a_setting(party: str, path: Path, monkeypatch) -> tuple[str, object, str]:
    """Let one reader look at `path`: the setting, the value that it goes on with, and why it stopped."""
    if party in ("mint-upload-token.py", "smoke-upload.py"):
        helper = _script(party, path, monkeypatch)
        return "EVERMATTER_UPLOAD_TOKEN", *_ended(getattr(helper, "_secret", None) or helper._token)
    monkeypatch.setenv("EVERMATTER_SERVICE_ENV", str(path))
    if party == "hook":
        name = "EVERMATTER_JWT_SIGNING_KEY"
        return name, credentials.service_env_value(name, path) or None, ""
    name = "EVERMATTER_JWT_SIGNING_KEY" if party == "agenda key" else "FASTMCP_HOME"
    if party == "auth":
        said = agenda_session.take_service_store()[0] or ""
    else:
        try:
            agenda_session._authority()
            said = ""
        except agenda_session._Unavailable as refused:
            said = refused.message
    return name, next((value for key, value in os.environ.items() if key.upper() == name), None), said


#: A value and whether a line can hold it without quotes; then what a line gives a setting, and whether each side reads one value.
_VALUES = [("plain", True), ("two words", True), ("a#b", True), ("a$b", True), ("back\\slash", True), ("é", True), ("a #b", False),
           ("a${HOME}b", False), ("a${b", False), ("'quoted'", False), ('"open', False), ("two\nlines", False)]
_LINES = [('{}="/srv/a"', True), ("{}=/srv/a", True), ("{}='/srv/a$b'", True), ('{}="/srv/a #b"', True), ("", True),
          ("{}=/srv/a # a note", False), ('{}="/srv/a" # a note', False), ("export {}=/srv/a", False),
          ("{}=/srv/${{HOME}}/a", False), ('OTHER="\n{}=/srv/a\n"', False), ('{}="/srv/a\\tb"', False)]


@pytest.mark.parametrize("party, case, agrees", [
    *((party, value, plain or party == "state binding") for value, plain in _VALUES
      for party in ("setup", "set-env.py", "set-rest-key.py", "set-upload-token.py", "state binding")
      if (party, value) != ("state binding", "two\nlines")),
    *((party, line, agrees) for line, agrees in _LINES for party in ("auth", "agenda store", "agenda key")),
    *((party, line, True) for line, _ in _LINES for party in ("mint-upload-token.py", "smoke-upload.py", "hook")),
])
def test_what_is_written_or_reported_is_what_the_server_uses(tmp_path, monkeypatch, party, case, agrees) -> None:
    """Every writer and reader of a settings file: the server has exactly that value, or one message says what to change."""
    from fastmcp import settings

    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setattr(settings, "home", tmp_path / "store")
    for name in [name for name in os.environ if env_compat.is_fastmcp_setting(name) or "JWT_SIGNING_KEY" in name]:
        del os.environ[name]
    os.environ |= {"HOME": "/srv/home", "EVERMATTER_GITHUB_USER_ID": "1234", "EVERMATTER_GITHUB_USERNAME": "example-owner"}
    path = tmp_path / "settings.env"

    def used(name: str) -> str | None:
        """The value that the server gets: from `.env` as it loads it, from `service.env` as its manager reads it."""
        if party in ("auth", "agenda store", "agenda key", "hook", "state binding"):
            return env_compat.service_file_settings(path.read_text(encoding="utf-8")).get(name)
        return env_compat.dotenv_settings(path)[0].get(name)

    if case in dict(_VALUES):
        path.write_text("OTHER=kept\n", encoding="utf-8")
        name, said = _write_a_setting(party, case, path, monkeypatch)
        if agrees:
            assert (used(name), said) == (case, "")
        else:
            assert path.read_text(encoding="utf-8") == "OTHER=kept\n"
            assert name in said and "No changes were written." in said and case not in said, said
        return
    setting = {"auth": "FASTMCP_HOME", "agenda store": "FASTMCP_HOME", "mint-upload-token.py": "EVERMATTER_UPLOAD_TOKEN",
               "smoke-upload.py": "EVERMATTER_UPLOAD_TOKEN"}.get(party, "EVERMATTER_JWT_SIGNING_KEY")
    lines = [case.format(setting)]
    if party == "agenda store":
        lines.append('EVERMATTER_JWT_SIGNING_KEY="synthetic"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    name, value, said = _read_a_setting(party, path, monkeypatch)
    assert name == setting
    if agrees and used(name) is not None:
        assert (value, said) == (used(name), "")
    elif agrees:
        assert value is None and (not said or name in said)
    else:
        assert str(path) in said and name in said and "write the line as" in said and "/srv/a" not in said.replace(str(path), "")


def test_patch_env_replaces_and_removes_export_prefixed_lines() -> None:
    text = "KEEP=1\nexport EXOMEM_OWNER_OAUTH_SUBJECT=github:1234\nexport OTHER=x\n"
    assert rsw.patch_env(text, {OWNER_KEY: None}) == "KEEP=1\nexport OTHER=x\n"
    assert rsw.patch_env(text, {OWNER_KEY: "github:5678"}) == (
        "KEEP=1\nexport EVERMATTER_OWNER_OAUTH_SUBJECT=github:5678\nexport OTHER=x\n"
    )


@pytest.mark.parametrize("separator", [" ", "\t", " \t ", "\t\t"])
def test_patch_env_removes_an_export_line_with_any_whitespace(separator: str) -> None:
    text = f"KEEP=1\nexport{separator}{OWNER_KEY}=github:1234\n"
    assert env_compat.settings_in(text) == {OWNER_KEY: "github:1234"}
    assert rsw.patch_env(text, {OWNER_KEY: None}) == "KEEP=1\n"


def test_no_remote_owner_removes_an_export_prefixed_binding(tmp_path: Path) -> None:
    """Removal must hold for python-dotenv too, which reads `export KEY=`."""
    from dotenv import dotenv_values

    env_path = tmp_path / ".env"
    env_path.write_text(f"KEEP=1\nexport {OWNER_KEY}=github:1234\n", encoding="utf-8")
    code, _, _ = _run(env_path, remote_owner=False)
    assert code == 0
    assert OWNER_KEY not in env_path.read_text(encoding="utf-8")
    assert OWNER_KEY not in dotenv_values(env_path)
    assert dotenv_values(env_path)["KEEP"] == "1"


def test_the_doctor_gate_does_not_see_a_removed_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A binding inherited from the shell or service must not outlive its
    removal from the file when the wizard's own doctor gate runs."""
    from evermatter.governance.principal import remote_owner_binding_state

    env_path = tmp_path / ".env"
    env_path.write_text(f"{OWNER_KEY}=github:1234\n", encoding="utf-8")
    monkeypatch.setenv(OWNER_KEY, "github:1234")
    seen: dict[str, str] = {}

    def doctor(**_kwargs):
        seen["state"] = remote_owner_binding_state()
        return SimpleNamespace(success=True, profile="remote", checks=[])

    code, _, _ = _run(env_path, remote_owner=False, doctor_fn=doctor, load_env_fn=rsw._load_env)
    assert code == 0
    assert seen["state"] == "unset"
    assert OWNER_KEY not in os.environ


# ============================================================================
# scripts/set-*.py — the one-line .env writers
# ============================================================================


@pytest.mark.parametrize(
    ("script", "argv", "key"),
    [
        ("set-env.py", ["EVERMATTER_DIARIZE", "1"], "DIARIZE"),
        ("set-rest-key.py", ["--force"], "REST_API_KEY"),
        ("set-upload-token.py", ["--force"], "UPLOAD_TOKEN"),
    ],
)
def test_the_env_helper_scripts_rewrite_an_old_line_as_one_evermatter_line(
    script: str, argv: list[str], key: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure: a helper run over an old `.env` replaced the line under its old name, or added a second one."""
    env_path = tmp_path / ".env"
    env_path.write_text(f"OTHER=kept\nEVERMATTER_{key}=old\nKB_MCP_{key}=older\n", encoding="utf-8")

    _script(script, env_path, monkeypatch, *argv).main()

    lines = env_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "OTHER=kept"
    assert [line.split("=", 1)[0] for line in lines[1:]] == [f"EVERMATTER_{key}"]
    assert not lines[1].endswith("=old")


@pytest.mark.parametrize("text, code", [
    ("OTHER=1\u2028EVERMATTER_REST_API_KEY=theirs\n", 0),
    ("OTHER=1\x0cEVERMATTER_JWT_SIGNING_KEY=theirs\n", 0),
    ("evermatter_rest_api_key=theirs\n", 2),
    ('A="\nEVERMATTER_VAULT_PATH=a"\nB="\nEVERMATTER_REST_API_KEY=theirs\n"\n', 2),
    ('A="\nEVERMATTER_JWT_SIGNING_KEY=theirs\n"\n', 2),
    ('A="an open quote\n', 0),
], ids=["line separator", "form feed", "lower case", "quotes change places", "own name in a quote", "open quote"])
def test_another_projects_file_ends_with_this_setups_settings_or_as_it_was(tmp_path, monkeypatch, text, code) -> None:
    """The server's own reader decides what the written file sets, not the lines that the wizard sees."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(folder_settings, "_http_server", False)
    monkeypatch.setattr(folder_settings, "_written", None)
    monkeypatch.setattr(env_compat, "apply_settings", lambda *_args, **_kwargs: True)
    env_path = tmp_path / ".env"
    env_path.write_text(text, encoding="utf-8")
    ended, said, _ = _run(None)
    assert ended == code, said
    written = env_path.read_text(encoding="utf-8")
    if code:
        assert written == text and "No changes were written" in said
        return
    settings = env_compat.dotenv_settings(env_path)[0]
    assert settings["EVERMATTER_BASE_URL"] == "https://kb.example.com" and settings["EVERMATTER_JWT_SIGNING_KEY"] != "theirs"
    assert "EVERMATTER_REST_API_KEY" not in settings

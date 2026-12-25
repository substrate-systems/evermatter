from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from evermatter import env_compat, server_auth
from evermatter.__main__ import main
from evermatter.auth_sessions import SessionRecord, SessionStoreUnavailable


def _record(*, generation: str = "current", status: str = "active") -> SessionRecord:
    return SessionRecord(
        schema_version=1,
        session_id="abcdefghijklmnop",
        token_digest="0" * 64,
        client_id="codex-client",
        scopes=("read",),
        issuer="https://kb.example.com",
        audience="https://kb.example.com/mcp",
        github_user_id=1234,
        github_login="octocat",
        issued_at=1_700_000_000.0,
        generation=generation,
        status=status,  # type: ignore[arg-type]
        revoked_at=1_700_000_001.0 if status == "revoked" else None,
        revocation_reason="operator" if status == "revoked" else None,
    )


@pytest.fixture(autouse=True)
def _empty_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The CLI loads the working directory's `.env`; run in an empty one, never a developer's."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FASTMCP_HOME", str(tmp_path / "fastmcp-home"))  # these tests name their session store
    return tmp_path


class FakeAuthority:
    def __init__(self, records: list[SessionRecord] | None = None) -> None:
        self.records = [_record()] if records is None else records
        self.tombstone_calls: list[tuple[str, str]] = []
        self.replace_calls = 0
        self.generation_reads = 0
        self.known_key = True

    async def has_generation(self) -> bool:
        return self.known_key

    async def list_sessions(self) -> list[SessionRecord]:
        return self.records

    async def current_generation(self) -> str:
        self.generation_reads += 1
        return "current"

    async def tombstone(self, session_id: str, *, reason: str) -> bool:
        self.tombstone_calls.append((session_id, reason))
        return session_id == "abcdefghijklmnop"

    async def replace_generation(self) -> str:
        self.replace_calls += 1
        return "new-secret-generation"


def _install_authority(monkeypatch: pytest.MonkeyPatch, authority: FakeAuthority) -> None:
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://kb.example.com/")
    monkeypatch.setattr(
        server_auth,
        "build_session_authority",
        lambda *, base_url: (
            authority
            if base_url == "https://kb.example.com"
            else pytest.fail(f"unexpected base URL: {base_url}")
        ),
        raising=False,
    )


def test_auth_sessions_json_is_secret_free_and_marks_generation_revoked(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    records = [
        _record(),
        replace(_record(), session_id="qrstuvwxyzABCDEF", generation="old"),
    ]
    authority = FakeAuthority(records)
    _install_authority(monkeypatch, authority)

    assert main(["auth", "sessions", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "sessions": [
            {
                "session_id": "abcdefghijklmnop",
                "client_id": "codex-client",
                "scopes": ["read"],
                "github_login": "octocat",
                "github_user_id": 1234,
                "issued_at": 1_700_000_000.0,
                "status": "active",
                "owner_equivalent": False,
                "ingress": "public",
            },
            {
                "session_id": "qrstuvwxyzABCDEF",
                "client_id": "codex-client",
                "scopes": ["read"],
                "github_login": "octocat",
                "github_user_id": 1234,
                "issued_at": 1_700_000_000.0,
                "status": "generation_revoked",
                "owner_equivalent": False,
                "ingress": "public",
            },
        ]
    }
    rendered = json.dumps(payload)
    assert "token_digest" not in rendered
    assert '"generation":' not in rendered
    assert "new-secret-generation" not in rendered


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        (None, [False, False]),
        ("github:1234", [True, False]),
        ("github:5678", [False, False]),
        ("github:01234", [False, False]),
    ],
)
def test_auth_sessions_marks_sessions_that_act_as_the_owner(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    binding: str | None,
    expected: list[bool],
) -> None:
    records = [
        _record(),
        replace(_record(), session_id="qrstuvwxyzABCDEF", github_user_id=5678),
    ]
    _install_authority(monkeypatch, FakeAuthority(records))
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "1234")
    if binding is None:
        monkeypatch.delenv("EVERMATTER_OWNER_OAUTH_SUBJECT", raising=False)
    else:
        monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", binding)

    assert main(["auth", "sessions", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["owner_equivalent"] for row in payload["sessions"]] == expected

    assert main(["auth", "sessions"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[2] for line in lines] == [
        "owner" if flag else "-" for flag in expected
    ]


def test_auth_revoke_one_uses_tombstone_and_custom_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    authority = FakeAuthority()
    _install_authority(monkeypatch, authority)

    assert main([
        "auth", "revoke", "abcdefghijklmnop", "--reason", "lost laptop", "--json"
    ]) == 0

    assert authority.tombstone_calls == [("abcdefghijklmnop", "lost laptop")]
    assert json.loads(capsys.readouterr().out) == {
        "revoked": True,
        "session_id": "abcdefghijklmnop",
    }


def test_auth_revoke_all_replaces_generation_without_printing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    authority = FakeAuthority()
    _install_authority(monkeypatch, authority)

    assert main(["auth", "revoke", "--all", "--json"]) == 0

    assert authority.replace_calls == 1
    output = capsys.readouterr().out
    assert json.loads(output) == {"revoked_all": True}
    assert "new-secret-generation" not in output


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_auth_revoke_all_names_its_store_and_fails_where_the_key_is_unknown(
    flags: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The exit code is 1 for a store that holds no record of the signing key."""
    from fastmcp import settings

    monkeypatch.setattr(settings, "home", tmp_path / "fastmcp-home")
    authority = FakeAuthority()
    _install_authority(monkeypatch, authority)
    store = str(tmp_path / "fastmcp-home" / "oauth-sessions")

    assert main(["auth", "revoke", "--all", *flags]) == 0
    printed = capsys.readouterr()
    assert store in printed.out + printed.err

    authority.known_key = False
    assert main(["auth", "revoke", "--all", *flags]) == 1
    printed = capsys.readouterr()
    assert store in printed.err and "revoked" not in (printed.out + printed.err).lower()
    assert authority.replace_calls == 1


def test_auth_revoke_all_names_shared_storage_without_its_credentials(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_authority(monkeypatch, FakeAuthority())
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", "https://user:synthetic-password@storage.example/v1?k=synthetic-query")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_NAMESPACE", "home-vault")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_TOKEN", "synthetic-token")

    assert main(["auth", "revoke", "--all"]) == 0
    printed = capsys.readouterr()
    assert "storage.example" in printed.out and "home-vault" in printed.out
    assert "synthetic" not in printed.out + printed.err


def test_listing_no_sessions_leaves_no_generation_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reading the generation creates it, and `revoke --all` would then take the store for one that knows the key."""
    authority = FakeAuthority([])
    _install_authority(monkeypatch, authority)
    assert main(["auth", "sessions"]) == 0
    assert authority.generation_reads == 0


def test_auth_revoke_of_an_unknown_session_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_authority(monkeypatch, FakeAuthority())
    assert main(["auth", "revoke", "--", "unknown-session"]) == 1
    assert capsys.readouterr().out == "Session unknown-session was not found.\n"
    assert main(["auth", "revoke", "--json", "--", "unknown-session"]) == 1
    assert json.loads(capsys.readouterr().out) == {"revoked": False, "session_id": "unknown-session"}


@pytest.mark.parametrize(
    "argv",
    [
        ["auth", "revoke"],
        ["auth", "revoke", "abcdefghijklmnop", "--all"],
        ["auth", "revoke", "--all", "--reason", ""],
    ],
)
def test_auth_usage_errors_exit_two(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


def test_auth_missing_config_exits_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("EVERMATTER_BASE_URL", raising=False)

    assert main(["auth", "sessions"]) == 2
    assert "EVERMATTER_BASE_URL" in capsys.readouterr().err


def test_auth_authority_loads_dotenv_from_service_working_directory(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("EVERMATTER_BASE_URL=https://dotenv.example.com\n", encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(tmp_path))
    # The loader writes the process environment: have monkeypatch remove what it writes.
    monkeypatch.setenv("EVERMATTER_BASE_URL", "removed-below")
    monkeypatch.delenv("EVERMATTER_BASE_URL")
    seen: list[str] = []
    monkeypatch.setattr(
        server_auth,
        "build_session_authority",
        lambda *, base_url: seen.append(base_url) or FakeAuthority([]),
    )

    assert main(["auth", "sessions", "--json"]) == 0
    assert seen == ["https://dotenv.example.com"]


def test_auth_promotes_legacy_env_after_loading_dotenv(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    authority = FakeAuthority([])
    monkeypatch.delenv("EVERMATTER_BASE_URL", raising=False)
    monkeypatch.delenv("KB_MCP_BASE_URL", raising=False)
    (tmp_path / ".env").write_text("KB_MCP_BASE_URL=https://legacy.example.com\n", encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(tmp_path))
    seen: list[str] = []
    monkeypatch.setattr(env_compat, "_advised", False)
    monkeypatch.setattr(
        server_auth,
        "build_session_authority",
        lambda *, base_url: seen.append(base_url) or authority,
        raising=False,
    )

    assert main(["auth", "sessions", "--json"]) == 0
    assert seen == ["https://legacy.example.com"]
    assert json.loads(capsys.readouterr().out) == {"sessions": []}
    os.environ.pop("EVERMATTER_BASE_URL", None)


def test_auth_factory_storage_failure_exits_one_without_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://kb.example.com")

    def fail_factory(*, base_url: str):
        raise OSError(f"cannot create store for {base_url} with secret-token")

    monkeypatch.setattr(
        server_auth, "build_session_authority", fail_factory, raising=False
    )

    assert main(["auth", "sessions"]) == 1
    error = capsys.readouterr().err
    assert "session authority unavailable" in error
    assert "secret-token" not in error


def test_auth_real_oauth_configuration_error_exits_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The merged session helper uses RuntimeError for invalid OAuth env."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://kb.example.com")
    monkeypatch.setenv("GITHUB_CLIENT_ID", "github-client")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "github-secret")
    monkeypatch.setenv("EVERMATTER_GITHUB_USERNAME", "octocat")
    monkeypatch.setenv("EVERMATTER_OAUTH_STORAGE_URL", "https://coordinator.example")
    monkeypatch.delenv("EVERMATTER_JWT_SIGNING_KEY", raising=False)

    def representative_session_helper(*, base_url: str):
        return server_auth.build_oauth(require_auth=True, base_url=base_url)

    monkeypatch.setattr(
        server_auth,
        "build_session_authority",
        representative_session_helper,
        raising=False,
    )

    assert main(["auth", "sessions"]) == 2
    error = capsys.readouterr().err
    assert "auth configuration error" in error
    assert "EVERMATTER_JWT_SIGNING_KEY" in error


def test_auth_authority_failure_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    authority = FakeAuthority()

    async def unavailable() -> list[SessionRecord]:
        raise SessionStoreUnavailable("coordinator rejected request with secret-token")

    authority.list_sessions = unavailable  # type: ignore[method-assign]
    _install_authority(monkeypatch, authority)

    assert main(["auth", "sessions"]) == 1
    error = capsys.readouterr().err
    assert "session authority unavailable" in error
    assert "secret-token" not in error

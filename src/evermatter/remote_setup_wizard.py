"""`evermatter setup --remote` — one-command guided remote-connector onboarding.

Collapses the six sharp manual steps of docs/remote-quickstart.md (pick a
tunnel, generate a signing key, populate `.env`, create the GitHub OAuth App,
verify the live triple, add the connector) into a single interactive,
idempotent wizard, so a non-engineer can expose Evermatter for claude.ai / iOS.

Every step is a converger: existing `.env` values are read back as defaults and
an already-set `EVERMATTER_JWT_SIGNING_KEY` is preserved (rotating it would orphan
the OAuth token store and force every client to re-authorize — see
server.build_server). Re-running is always safe.

The env-var contract is the source of truth in `server.build_server`
(require_auth branch): EVERMATTER_BASE_URL, GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET,
EVERMATTER_GITHUB_USERNAME, EVERMATTER_GITHUB_USER_ID, EVERMATTER_JWT_SIGNING_KEY, plus
EVERMATTER_VAULT_PATH and credentials for each endpoint when shared session storage is configured.

CLI-only by design: it writes `.env` (secrets), reloads the environment, and
runs doctor's live probes. All side-effect seams (`input_fn`, `print_fn`,
`doctor_fn`, `load_env_fn`, `env_path`) are injectable so tests never write a
real `.env` or touch the network.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import doctor as doctor_module
from . import env_compat, folder_settings

_TUNNELS = ("ngrok", "cloudflare")


# --------------------------------------------------------------------------- #
# Pure helpers — unit-tested directly (no I/O, no network).
# --------------------------------------------------------------------------- #


class BaseUrlError(ValueError):
    """EVERMATTER_BASE_URL failed validation (empty / no scheme / trailing slash / /mcp)."""


def generate_signing_key() -> str:
    """A fresh, stable JWT signing key — `secrets.token_urlsafe(48)` (64 chars)."""
    return secrets.token_urlsafe(48)


def generate_storage_credential() -> str:
    """Generate the bearer for the local coordinator."""
    return secrets.token_urlsafe(48)


def resolve_github_user(username: str) -> dict[str, Any]:
    """Resolve GitHub's immutable numeric user ID for a login."""
    import httpx

    response = httpx.get(
        f"https://api.github.com/users/{username}",
        headers={"Accept": "application/vnd.github+json"},
        timeout=10.0,
        follow_redirects=False,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("GitHub returned an invalid user response")
    return payload


def _positive_user_id(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("GitHub user ID must be a positive integer")
    try:
        user_id = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError("GitHub user ID must be a positive integer") from None
    if user_id <= 0:
        raise ValueError("GitHub user ID must be a positive integer")
    return user_id


def validate_base_url(raw: str) -> str:
    """Return `raw` trimmed, or raise BaseUrlError.

    The connector's OAuth discovery and the `resource` metadata are built by
    concatenating `/mcp`, `/auth/callback`, and `/.well-known/...` onto this
    value, so it must be the BARE public origin: an http(s) scheme, no trailing
    slash, and no `/mcp` suffix. A trailing slash or a pasted `/mcp` endpoint
    is the single most common cause of `mcp_registration_failed`.
    """
    url = (raw or "").strip()
    if not url:
        raise BaseUrlError("EVERMATTER_BASE_URL is empty — set the public HTTPS origin.")
    if not (url.startswith("https://") or url.startswith("http://")):
        raise BaseUrlError(
            f"EVERMATTER_BASE_URL must include the scheme, e.g. https://{url}"
        )
    if url.endswith("/"):
        raise BaseUrlError(
            f"EVERMATTER_BASE_URL must not end with a trailing slash: {url!r}. "
            f"Use {url.rstrip('/')!r}."
        )
    if url.endswith("/mcp"):
        raise BaseUrlError(
            f"EVERMATTER_BASE_URL must be the bare origin, not the /mcp endpoint: "
            f"{url!r}. Use {url[: -len('/mcp')]!r} (the wizard appends /mcp itself)."
        )
    return url


def connector_url(base_url: str) -> str:
    """The exact URL to paste into claude.ai's Add-custom-connector field."""
    return f"{base_url}/mcp"


def plugin_url(base_url: str) -> str:
    """Where this server serves its one-upload Claude plugin."""
    from .self_hosted_plugin import ROUTE

    return f"{base_url}{ROUTE}"


def callback_url(base_url: str) -> str:
    """The GitHub OAuth App's Authorization callback URL."""
    return f"{base_url}/auth/callback"


def _lines(text: str) -> list[str]:
    """The lines of `.env` text as python-dotenv ends them; `str.splitlines` ends one at other characters too."""
    lines = re.split(r"\r\n|\r|\n", text)
    return lines if lines[-1] else lines[:-1]


def _env_line_key(line: str) -> tuple[str | None, str]:
    """`(KEY, prefix)` for an assignment line, else `(None, "")`.

    A leading `export ` is part of the line's syntax, not of the key, exactly
    as python-dotenv (which the service uses to load the file) reads it.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None, ""
    prefix = ""
    parts = stripped.split(None, 1)
    if len(parts) == 2 and parts[0] == "export":
        prefix = "export "
        stripped = parts[1]
    key = stripped.partition("=")[0].strip()
    return (key or None), prefix


def patch_env(existing: str, updates: dict[str, str | None]) -> str:
    """Merge `updates` into `.env` text, preserving every unrelated line.

    `updates` is keyed by the setting's internal name (`EVERMATTER_X`) and writes it under the
    product name `EVERMATTER_X`. The first line that sets the setting under any of its three
    names is replaced IN PLACE (position, and any surrounding comments/blank lines,
    preserved); every other line for it is removed, so the file never holds a setting under
    two names and an alias line cannot bring an old value back. A new key is appended. A
    `None` value removes every line for the setting instead. `export KEY=` lines count as
    `KEY` and keep their prefix when replaced. Comments, keys the wizard doesn't own and
    settings it doesn't update are never touched. Always returns text ending in a single
    newline (empty input with no updates returns "").
    """
    owner = {name: key for key in updates for name in env_compat.names_for(key)}
    pending = {key: value for key, value in updates.items() if value is not None}
    out: list[str] = []
    for line in _lines(existing):
        name, prefix = _env_line_key(line)
        key = owner.get(name) if name is not None else None
        if key is None:
            out.append(line)
        elif key in pending:
            out.append(f"{prefix}{env_compat.emitted_name(key)}={pending.pop(key)}")
        # else: the setting is removed, or this is another line of one already written.
    # Append any keys not already present, in the caller's insertion order.
    for key, value in pending.items():
        out.append(f"{env_compat.emitted_name(key)}={value}")
    text = "\n".join(out)
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def _without_held(text: str, updates: dict[str, str | None]) -> dict[str, str | None]:
    """`updates` without each value that `text` already gives under the setting's `EVERMATTER_X` name alone.

    Such a line stays as the person wrote it, with the quotes that its value may need.
    """
    held = env_compat.settings_in(text, *updates)
    spelled = [name for line in _lines(text) if (name := _env_line_key(line)[0]) is not None]

    def stays(key: str, value: str | None) -> bool:
        written = env_compat.emitted_name(key)
        own = {name for name in spelled if name.upper() in env_compat.names_for(key)}
        return value is not None and own == {written} and held.get(written) == value

    return {key: value for key, value in updates.items() if not stays(key, value)}


def _misread(before: str, patched: str, updates: dict[str, str | None], text: str) -> list[str]:
    """What the server's reader does not find in `patched` as `before` with `updates` applied gives it, and what else
    of the whole old `text`, another program's settings included, has not the same expanded value.

    A name without a value sets nothing, so it counts as absent. Only this product's names and those of `updates` are
    given: any other can be a piece of a secret whose quotes are broken, so its line in `text` stands for it.
    """
    rewritten = {name for key in updates for name in env_compat.names_for(key)}
    expected = {name: value for name, value in env_compat.settings_in(before, *updates).items()
                if name not in rewritten}
    expected |= {env_compat.emitted_name(key): value for key, value in updates.items()}
    found = env_compat.settings_in(patched, *updates)
    wrong = {name for name in expected.keys() | found.keys() if expected.get(name) != found.get(name)}
    old, new = env_compat.expanded_in(text), env_compat.expanded_in(patched)
    changed = {name for name in old.keys() | new.keys() if name not in rewritten and old.get(name) != new.get(name)}
    ours = {name for name in changed if name.startswith(env_compat.SETTING_PREFIXES)}
    lines = env_compat.setting_lines(text)
    others = sorted({lines[name] for name in changed - ours if name in lines})
    said = sorted(wrong | ours) + [f"the setting on line {line}" for line in others]
    return said or sorted(env_compat.emitted_name(key) for key in updates) if changed else said


def merged_env(
    env_path: Path, text: str, updates: dict[str, str | None], *, before: str | None = None,
    remedy: str = ("Correct the quotes, each # and each second line for a name in that file, or the new value; and give a "
                   "line that uses ${NAME} its plain value."),
) -> tuple[str, str | None]:
    """`text` of the file at `env_path` with `updates` merged; and None, or the sentences that say why it must not be
    written and what to change. They name settings and never a value.

    The server must read each update back as given, and every other setting as it was. It expands a `${NAME}`, so an
    update may hold one only when the file held that same text for the setting. `before` is the part of `text` whose
    settings count; without it, all do.
    """
    before = text if before is None else before
    held = env_compat.rename_settings(env_compat.settings_in(before, *updates))[0]
    if expanded := [env_compat.emitted_name(key) for key, value in updates.items()
                    if value is not None and "${" in value and held.get(key) != value]:
        return text, (f"the value for {' and '.join(expanded)} holds ${{, which the server would replace. "
                      "Give a value without it.")
    written = _without_held(before, updates)
    patched = patch_env(text, written)
    if misread := _misread(before, patched, updates, text):
        return text, (f"with the new lines added, {folder_settings.shown(env_path)} would not set "
                      f"{' and '.join(misread)} as intended. {remedy}")
    if unread := _unread_lines(text, written):
        lines = " and ".join(str(number) for number in unread)
        return text, (f"this command would replace what line {lines} of {folder_settings.shown(env_path)} sets, and the "
                      "server cannot read it there. Correct the quotes on that line or above it, or remove the line.")
    return patched, None


def _unread_lines(text: str, updates: dict[str, str | None]) -> list[int]:
    """The lines of `text` that spell a setting of `updates` and that the server's reader does not read as one.

    A broken quote hides its own line and often the next. The setting then looks unset, and `patch_env` would replace a
    value that nobody saw.
    """
    owned = {name for key in updates for name in env_compat.names_for(key)}
    read = set(env_compat.read_lines(text))
    return [number for number, line in enumerate(_lines(text), start=1)
            if (name := _env_line_key(line)[0]) in owned and (name, number) not in read]


class NotWrittenError(Exception):
    """Nothing was written; the message says why and what to do."""


def write_env(env_path: Path, text: str) -> str | None:
    """Write `text`, which holds secrets, for its owner alone from the first byte; or say that others may read it.

    A file of another user would give that user the secrets, so it raises `NotWrittenError` before it writes.
    """
    text.encode("utf-8")  # a text that cannot be stored leaves the file as it was
    foreign = NotWrittenError(f"{folder_settings.shown(env_path)} belongs to another user of this computer, who could "
                               "read the secrets. Run the command as that user, or make the file your own.")
    new = not os.path.lexists(env_path)
    if not new and os.name == "posix" and env_path.exists() and env_path.stat().st_uid != os.geteuid():
        raise foreign
    problem = None
    # A file that appears now is not taken for the new one, and the file that is open is the one that is judged.
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if new else 0)
    try:
        opened = os.open(env_path, flags, 0o600)
    except FileExistsError:
        raise NotWrittenError(f"{folder_settings.shown(env_path)} appeared while this command ran. Run it again.") from None
    with os.fdopen(opened, "w", encoding="utf-8") as handle:
        if not new and os.name == "posix" and os.fstat(handle.fileno()).st_uid != os.geteuid():
            raise foreign
        try:
            if os.name == "posix":
                # The open file, not its name, which another user of a shared folder could point elsewhere by now.
                os.fchmod(handle.fileno(), 0o600)
                shared = bool(os.fstat(handle.fileno()).st_mode & 0o077)
            else:
                env_path.chmod(0o600)
                shared = False
        except OSError:
            shared = True
        if shared:
            problem = (f"other users of this computer may read {folder_settings.shown(env_path)}, which holds secrets: its "
                       "rights could not be set. Let only its owner read it")
        handle.truncate(0)
        handle.write(text)
    return problem


def set_one(env_path: Path, key: str, value: str) -> None:
    """Set one setting in the file at `env_path`, for a script; it ends with a message when nothing can be written."""
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    patched, refused = merged_env(env_path, text, {key: value})
    if refused is not None:
        raise SystemExit(f"refusing: {refused} No changes were written.")
    try:
        problem = write_env(env_path, patched)
    except NotWrittenError as error:
        raise SystemExit(f"refusing: {error} No changes were written.") from None
    if problem is not None:
        print(f"warning: {problem}.", file=sys.stderr)


def render_oauth_fields(base_url: str) -> str:
    """The exact GitHub OAuth App fields to create, callback derived from base_url."""
    lines = [
        "Create a GitHub OAuth App — https://github.com/settings/developers",
        "  → OAuth Apps → New OAuth App — with these EXACT fields:",
        "",
        "    Application name             Evermatter",
        f"    Homepage URL                 {base_url}",
        f"    Authorization callback URL   {callback_url(base_url)}",
        "",
        "  Register it, then 'Generate a new client secret', and copy the",
        "  Client ID + Client Secret below.",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def _default_env_path() -> Path:
    return Path.cwd() / ".env"


def _ask(input_fn, prompt: str, default: str = "") -> str:
    """The answer, else `default`. A default with a line break took in the lines after it, which can hold a secret."""
    default = "" if "\n" in default or "\r" in default else default
    suffix = f" [{default}]" if default else ""
    answer = input_fn(f"{prompt}{suffix}: ").strip()
    return answer or default


def _prompt_tunnel(input_fn, print_fn) -> str:
    print_fn("Which public ingress will front this host?")
    print_fn("  1) ngrok       — no domain needed (free static dev domain)")
    print_fn("  2) cloudflare  — recommended if you own a domain")
    while True:
        choice = input_fn("Tunnel [1/2 or ngrok/cloudflare]: ").strip().lower()
        if choice in ("1", "ngrok", "n"):
            return "ngrok"
        if choice in ("2", "cloudflare", "cloudflared", "c"):
            return "cloudflare"
        print_fn("  Please answer 1/ngrok or 2/cloudflare.")


def _prompt_base_url(input_fn, print_fn, default: str) -> str:
    while True:
        raw = _ask(input_fn, "Public HTTPS base URL (no trailing slash, no /mcp)", default)
        try:
            return validate_base_url(raw)
        except BaseUrlError as e:
            print_fn(f"  {e}")


def _load_env(env_path: Path) -> None:
    """Reload `.env` into os.environ so doctor's remote checks see fresh values."""
    env_compat.load_dotenv(env_path, override=True, use_fastmcp=False)


def _oauth_app_notice(path: Path, text: str) -> str | None:
    """What to say when a file that is not used here holds another GitHub OAuth App, which this setup would replace."""
    settings = env_compat.settings_in(text)
    held = [name for name in ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET") if settings.get(name)]
    if not held:
        return None
    return (
        f"{folder_settings.shown(path)} already sets {' and '.join(held)}. Run the command from another folder. "
        f"{folder_settings.OWN_FOLDER}: set {folder_settings.SETTING} to {folder_settings.shown(path.parent)} "
        "to continue with that file"
    )


def _print_asking_line(print_fn: Callable[[str], None], before: str, env_path: Path, command: str = "") -> None:
    """Print `before` and the line that makes the file at `env_path` count, with `command` below it when given."""
    line = folder_settings.asking_line(env_path.parent)
    every = (f"{folder_settings.OWN_FOLDER}, because every line of {folder_settings.shown(env_path)} then counts, and a "
             "server that is started there takes every line of that file too")
    if line is None:
        print_fn(f"{before} {every}: set {folder_settings.SETTING} to that folder in the environment first.")
        return
    shell = "PowerShell, in " if os.name == "nt" else ""
    print_fn(f"{before} {every}: run {'these two lines' if command else 'this line'} in {shell}that folder:")
    print_fn(f"  {line}")
    if command:
        print_fn(f"  {command}")


def run_remote_setup(
    *,
    vault: str | None = None,
    base_url: str | None = None,
    tunnel: str | None = None,
    github_client_id: str | None = None,
    github_client_secret: str | None = None,
    github_username: str | None = None,
    github_user_id: str | int | None = None,
    remote_owner: bool | None = None,
    yes: bool = False,
    probe: bool = True,
    env_path: Path | None = None,
    input_fn=input,
    print_fn=print,
    doctor_fn=None,
    load_env_fn=None,
    github_user_resolver: Callable[[str], dict[str, Any]] | None = None,
) -> int:
    doctor_fn = doctor_fn or doctor_module.doctor
    load_env_fn = load_env_fn or _load_env
    github_user_resolver = github_user_resolver or resolve_github_user
    # Another project's file in this folder: the wizard adds its lines there, and takes none that it did not write.
    foreign = folder_settings.unused_file() if env_path is None else None
    env_path = env_path or _default_env_path()

    steps: list[tuple[str, str]] = []

    def report(name: str, status: str) -> None:
        steps.append((name, status))
        print_fn(f"  {name}: {status}")

    def finish() -> int:
        print_fn("")
        print_fn("Summary:")
        for name, status in steps:
            print_fn(f"  {name:<12} {status}")
        return 1 if any("[failed" in s for _, s in steps) else 0

    print_fn("evermatter setup --remote")
    print_fn("")

    from .dotenv_guard import dotenv_load_guard

    def refuse_vault_env(selected_vault: str | None) -> bool:
        if dotenv_load_guard(
            env_path, vault=Path(selected_vault) if selected_vault else None
        ) is not None:
            return False
        print_fn(
            f"setup --remote: refusing to write secrets to {folder_settings.shown(env_path)} -- it is "
            "inside a vault, whose files remote principals can write through sync. "
            "Re-run this command from a working directory outside the vault. "
            "No changes were written."
        )
        return True

    if refuse_vault_env(vault):
        return 2

    existing_text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    if foreign is not None and (
        said := folder_settings.notice(foreign, without="Run the command from another folder.")
        or _oauth_app_notice(foreign, existing_text)
    ) is not None:
        print_fn(f"setup --remote: {said}. No changes were written.")
        return 2
    # This command writes credentials, so a conflict between names refuses it rather than pick.
    env_compat.refuse_process_conflicts(every_setting=True)
    # The stop above leaves no setting in another project's file, so no answer may start from one.
    before = existing_text if foreign is None else ""
    existing = env_compat.canonical_settings(env_compat.settings_in(before), source="the .env file", refuse_all=True)

    def _existing(key: str) -> str:
        return existing.get(key) or os.environ.get(key, "")

    # 1. Tunnel choice (guidance only — informs the closing next-steps).
    if tunnel is None:
        if yes:
            print_fn("setup --remote: --yes requires --tunnel ngrok|cloudflare.")
            return 2
        tunnel = _prompt_tunnel(input_fn, print_fn)
    tunnel = tunnel.strip().lower()
    if tunnel not in _TUNNELS:
        print_fn(f"setup --remote: unknown tunnel {tunnel!r} (expected ngrok|cloudflare).")
        return 2
    report("tunnel", f"[done] {tunnel}")

    # 2. Vault path — the remote service reads it from .env, nothing else.
    if not vault:
        if yes:
            print_fn("setup --remote: --yes requires --vault.")
            return 2
        vault = _ask(input_fn, "Vault folder", _existing("EVERMATTER_VAULT_PATH"))
    if not vault:
        print_fn("setup --remote: a vault path is required.")
        return 2
    # A kept `${NAME}` stays as the file has it.
    vault_path = vault if "${" in vault else str(Path(vault).expanduser())
    if refuse_vault_env(vault_path):
        return 2
    report("vault", f"[done] {vault_path}")

    # 3. Public base URL — validated (no trailing slash, no /mcp).
    if base_url is None:
        if yes:
            print_fn("setup --remote: --yes requires --base-url.")
            return 2
        base_url = _prompt_base_url(input_fn, print_fn, _existing("EVERMATTER_BASE_URL"))
    else:
        try:
            base_url = validate_base_url(base_url)
        except BaseUrlError as e:
            print_fn(f"setup --remote: {e}")
            return 2
    report("base_url", f"[done] {base_url}")

    # 4. Print the exact GitHub OAuth App fields, then collect the credentials.
    print_fn("")
    print_fn(render_oauth_fields(base_url))
    print_fn("")
    if not github_client_id:
        if yes:
            print_fn("setup --remote: --yes requires --github-client-id.")
            return 2
        github_client_id = _ask(input_fn, "GitHub Client ID", _existing("GITHUB_CLIENT_ID"))
    if not github_client_secret:
        existing_secret = _existing("GITHUB_CLIENT_SECRET")
        if yes:
            if not existing_secret:
                print_fn("setup --remote: --yes requires --github-client-secret.")
                return 2
            github_client_secret = existing_secret
        elif existing_secret:
            entered = input_fn(
                "GitHub Client Secret [press Enter to keep existing]: "
            ).strip()
            github_client_secret = entered or existing_secret
        else:
            github_client_secret = _ask(input_fn, "GitHub Client Secret")
    if not github_username:
        if yes:
            print_fn("setup --remote: --yes requires --github-username.")
            return 2
        github_username = _ask(
            input_fn, "GitHub username allowed to sign in", _existing("EVERMATTER_GITHUB_USERNAME")
        )
    if not (github_client_id and github_client_secret and github_username):
        print_fn("setup --remote: client id, client secret, and GitHub username are all required.")
        return 2
    report("oauth_app", "[done] fields printed + credentials captured")

    # GitHub login names are mutable; pin authorization to GitHub's immutable
    # positive numeric subject. Preserve a prior ID unless an explicit flag
    # confirms the same value. Otherwise resolve it once from GitHub.
    existing_user_id = _existing("EVERMATTER_GITHUB_USER_ID").strip()
    try:
        preserved_user_id = (
            _positive_user_id(existing_user_id) if existing_user_id else None
        )
        if github_user_id is not None:
            resolved_user_id = _positive_user_id(github_user_id)
            if (
                preserved_user_id is not None
                and resolved_user_id != preserved_user_id
            ):
                raise ValueError(
                    "--github-user-id conflicts with existing EVERMATTER_GITHUB_USER_ID"
                )
            report("github_id", "[done] supplied explicitly")
        else:
            identity = github_user_resolver(github_username)
            resolved_login = str(identity.get("login") or "").strip().casefold()
            if resolved_login != github_username.strip().casefold():
                raise ValueError(
                    "GitHub resolved a different login; use the canonical login or "
                    "provide --github-user-id for offline setup"
                )
            online_user_id = _positive_user_id(identity.get("id"))
            if (
                preserved_user_id is not None
                and online_user_id != preserved_user_id
            ):
                raise ValueError(
                    "GitHub login resolves to a different immutable user ID than "
                    "the existing EVERMATTER_GITHUB_USER_ID"
                )
            resolved_user_id = preserved_user_id or online_user_id
            report(
                "github_id",
                "[skipped: existing ID verified and kept stable]"
                if preserved_user_id is not None
                else "[done] resolved immutable ID",
            )
    except Exception as error:  # noqa: BLE001 - setup boundary, before any write
        print_fn(f"setup --remote: could not establish GitHub identity: {error}")
        return 2

    # Whether remote sign-ins by this account act as the owner. Separate from
    # who may sign in: an install may admit a delegate account, so this is
    # asked, never inferred. `--yes` changes it only when a flag says so.
    if remote_owner is None and not yes:
        answer = input_fn(
            f"Is {github_username} your own GitHub account? Remote sign-ins by it "
            "will act as you, the owner. [Y/n]: "
        )
        remote_owner = answer.strip().casefold() in ("", "y", "yes")
    if remote_owner is None:
        report("remote_owner", "[skipped: unchanged]")
    elif remote_owner:
        report("remote_owner", "[done] remote sign-ins act as the owner")
    else:
        report("remote_owner", "[done] remote sign-ins stay a separate principal")

    # 5. JWT signing key — generate ONCE and keep it (rotating orphans the store).
    signing_key = _existing("EVERMATTER_JWT_SIGNING_KEY")
    if signing_key:
        report("signing_key", "[skipped: already set — kept stable]")
    else:
        signing_key = generate_signing_key()
        report("signing_key", "[done] generated")

    from .remote_oauth_storage import storage_endpoint
    from .writer_lease import single_host_origin

    # Only services on the same coordinator share a credential. Validate the settings before writing.
    writer_url = _existing("EVERMATTER_WRITER_LEASE_URL").strip()
    writer_vault_id = _existing("EVERMATTER_WRITER_LEASE_VAULT_ID").strip()
    writer_replica_id = _existing("EVERMATTER_WRITER_LEASE_REPLICA_ID").strip()
    storage_url = _existing("EVERMATTER_OAUTH_STORAGE_URL").strip()
    storage_namespace = (
        _existing("EVERMATTER_OAUTH_STORAGE_NAMESPACE").strip()
        or writer_vault_id
    )
    shared_auth = any(
        _existing(key).strip() for key in doctor_module.SHARED_AUTH_ENV_KEYS
    )
    coordinator_credential: str | None = None
    storage_credential: str | None = None
    if shared_auth:
        missing_ha = [
            name
            for name, value in (
                ("EVERMATTER_WRITER_LEASE_URL", writer_url),
                ("EVERMATTER_WRITER_LEASE_VAULT_ID", writer_vault_id),
                ("EVERMATTER_WRITER_LEASE_REPLICA_ID", writer_replica_id),
                ("EVERMATTER_OAUTH_STORAGE_URL", storage_url),
                ("EVERMATTER_OAUTH_STORAGE_NAMESPACE or EVERMATTER_WRITER_LEASE_VAULT_ID", storage_namespace),
            )
            if not value
        ]
        if missing_ha:
            print_fn(
                "setup --remote: shared session storage requires "
                f"{', '.join(missing_ha)}. No changes were written."
            )
            return 2
    try:
        single_host_origin(writer_url or None, _existing("EVERMATTER_WRITER_LEASE_TOPOLOGY").strip())
    except ValueError as error:
        print_fn(f"setup --remote: {error}. No changes were written.")
        return 2
    if shared_auth:
        try:
            shared = storage_endpoint(writer_url) == storage_endpoint(storage_url)
        except ValueError as error:
            print_fn(f"setup --remote: {error} No changes were written.")
            return 2
        storage_credential = _existing("EVERMATTER_OAUTH_STORAGE_TOKEN").strip()
        if not shared and not storage_credential:
            print_fn(
                "setup --remote: set EVERMATTER_OAUTH_STORAGE_TOKEN for the separate OAuth storage endpoint. "
                "No changes were written."
            )
            return 2
        configured = {
            _existing("EVERMATTER_LEASE_COORDINATOR_TOKEN").strip(),
            _existing("EVERMATTER_WRITER_LEASE_TOKEN").strip(),
        }
        if shared:
            configured.add(storage_credential)
        configured.discard("")
        if len(configured) > 1:
            print_fn(
                "setup --remote: credential conflict. Tokens for the same coordinator must match. "
                "No changes were written."
            )
            return 2
        coordinator_credential = next(iter(configured), None) or generate_storage_credential()
        if shared:
            storage_credential = coordinator_credential
        report(
            "ha_auth",
            "[skipped: existing coordinator credential preserved]"
            if configured
            else "[done] generated coordinator credential",
        )

    # 6. Patch .env in place, preserving every other line. The keys are internal names;
    # `patch_env` writes each as EVERMATTER_X and removes its other spellings.
    updates: dict[str, str | None] = {
        "EVERMATTER_VAULT_PATH": vault_path,
        "EVERMATTER_BASE_URL": base_url,
        "GITHUB_CLIENT_ID": github_client_id,
        "GITHUB_CLIENT_SECRET": github_client_secret,
        "EVERMATTER_GITHUB_USERNAME": github_username,
        "EVERMATTER_GITHUB_USER_ID": str(resolved_user_id),
        "EVERMATTER_JWT_SIGNING_KEY": signing_key,
    }
    if remote_owner is not None:
        updates["EVERMATTER_OWNER_OAUTH_SUBJECT"] = (
            f"github:{resolved_user_id}" if remote_owner else None
        )
    if storage_credential is not None:
        updates.update(
            {
                "EVERMATTER_LEASE_COORDINATOR_TOKEN": coordinator_credential,
                "EVERMATTER_WRITER_LEASE_TOKEN": coordinator_credential,
                "EVERMATTER_OAUTH_STORAGE_TOKEN": storage_credential,
            }
        )
    if refuse_vault_env(vault_path):
        return 2
    remedy = {} if foreign is None else {"remedy": "Run the command from another folder."}
    patched, refused = merged_env(env_path, existing_text, updates, before=before, **remedy)
    if refused is not None:
        print_fn(f"setup --remote: {refused} No changes were written.")
        return 2
    try:
        problem = write_env(env_path, patched)
    except NotWrittenError as error:
        print_fn(f"setup --remote: {error} No changes were written.")
        return 2
    report("env", f"[done] wrote {folder_settings.shown(env_path)}")
    if problem is not None:
        print_fn(f"  warning: {problem}.")

    # 7. Reload the freshly-written .env, then run doctor as a HARD gate. A key
    # this run removed must not survive in the process environment (inherited
    # from the shell or service), or the gate would judge the old value.
    for removed_key in [key for key, value in updates.items() if value is None]:
        for name in env_compat.names_for(removed_key):
            os.environ.pop(name, None)
    if foreign is None:
        load_env_fn(env_path)
    else:
        written = {env_compat.emitted_name(key): value for key, value in updates.items() if value is not None}
        env_compat.apply_settings(written, override=True)
    # What the server makes of a kept `${NAME}` is in the environment now.
    vault_path, base_url = (os.environ.get(name, value) if "${" in value else value for name, value in (
        ("EVERMATTER_VAULT_PATH", vault_path), ("EVERMATTER_BASE_URL", base_url)))
    folder_settings.wrote(env_path)
    # The file just written may lie in a folder that does not count, and then the next run would stop at it.
    asks_first = env_path == _default_env_path() and not folder_settings.is_used(env_path.parent)
    dr = doctor_fn(vault=vault_path, profile="remote", probe=probe)
    if dr.success:
        report("doctor", f"[done] remote preflight passed{'' if probe else ' (offline — no --probe)'}")
    else:
        print_fn("")
        print_fn(doctor_module.render_human(dr))
        report("doctor", "[failed: remote preflight reported failures]")
        print_fn("")
        print_fn(
            f"Fix the FAIL rows above and re-run {'setup as below' if asks_first else '`evermatter setup --remote`'}. "
            "The most common causes: the server isn't running (`evermatter --transport http`), or "
            "the tunnel isn't up / forwarding to 127.0.0.1:8765 yet."
        )
        if asks_first:
            _print_asking_line(print_fn, "The next run does not read this file by itself.", env_path,
                               "evermatter setup --remote")
        return finish()

    # 8. Success — print the connector URL and tunnel-specific next steps.
    print_fn("")
    print_fn("Ready. Install Evermatter in Claude with one upload:")
    print_fn(f"  1. Download {plugin_url(base_url)}")
    print_fn("  2. Upload that file as a plugin in Claude.")
    print_fn("  3. Open the plugin's Connectors tab, connect Evermatter and sign in")
    print_fn(f"     with the GitHub account: {github_username}")
    print_fn("  The plugin brings the connection, every skill and the hooks. To add only")
    print_fn("  the connection instead: Settings → Connectors → Add custom connector →")
    print_fn(f"      {connector_url(base_url)}")
    print_fn("")
    if tunnel == "ngrok":
        print_fn("ngrok notes:")
        print_fn(
            "  - Free tier caps at ~120 requests/minute. claude.ai's connector "
            "registration sends a burst; if the add stalls, check the ngrok "
            "dashboard for 429s and retry after a minute (or use Cloudflare)."
        )
        print_fn(
            "  - UNVERIFIED: whether that 120 req/min cap survives the OAuth "
            "registration burst has not been load-tested. It is the same failure "
            "class that broke Tailscale Funnel for no-domain users — verify live."
        )
        print_fn(
            "  - A one-time browser interstitial fires on a fresh ngrok session; "
            "open the URL once and click through it before adding the connector."
        )
    else:
        print_fn("Cloudflare notes:")
        print_fn(
            "  - Bring the named tunnel up (scripts/setup-cloudflared.ps1 or "
            "`docker compose --profile cloudflared up -d`) and confirm it forwards "
            "to 127.0.0.1:8765."
        )
    if asks_first:
        print_fn("")
        _print_asking_line(print_fn, "A later `evermatter setup --remote` or `evermatter doctor` in this folder needs "
                           "one setting first.", env_path)
    return finish()


def remote_setup_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter setup --remote",
        description=(
            "Guided remote-connector setup: pick a tunnel, generate a stable JWT "
            "signing key, write/patch .env (validating EVERMATTER_BASE_URL), print the "
            "exact GitHub OAuth App fields, gate on `doctor --profile remote "
            "--probe`, and print the connector URL. Idempotent; existing .env keys "
            "and an existing signing key are preserved."
        ),
    )
    parser.add_argument("--vault", help="Vault root (default: prompt, or existing .env / $EVERMATTER_VAULT_PATH).")
    parser.add_argument("--base-url", dest="base_url", help="Public HTTPS origin, no trailing slash, no /mcp.")
    parser.add_argument("--tunnel", choices=_TUNNELS, help="Ingress you'll front the host with.")
    parser.add_argument("--github-client-id", dest="github_client_id", help="GitHub OAuth App Client ID.")
    parser.add_argument("--github-client-secret", dest="github_client_secret", help="GitHub OAuth App Client Secret.")
    parser.add_argument("--github-username", dest="github_username", help="The single GitHub login allowed to sign in.")
    parser.add_argument(
        "--github-user-id",
        dest="github_user_id",
        help="Immutable positive numeric GitHub user ID (avoids the setup lookup).",
    )
    owner = parser.add_mutually_exclusive_group()
    owner.add_argument(
        "--remote-owner", dest="remote_owner", action="store_const", const=True,
        help="Remote sign-ins by this GitHub account act as you, the owner "
        "(writes EVERMATTER_OWNER_OAUTH_SUBJECT).",
    )
    owner.add_argument(
        "--no-remote-owner", dest="remote_owner", action="store_const", const=False,
        help="Remote sign-ins stay a separate non-owner principal "
        "(removes EVERMATTER_OWNER_OAUTH_SUBJECT).",
    )
    parser.add_argument(
        "--yes", action="store_true",
        help="Non-interactive; requires --vault, --base-url, --tunnel, and the three --github-* flags.",
    )
    parser.add_argument(
        "--no-probe", dest="probe", action="store_false",
        help="Run doctor's remote env checks WITHOUT the live endpoint probes "
        "(use before the server/tunnel are up; the probe gate is on by default).",
    )
    parser.set_defaults(probe=True)
    args = parser.parse_args(argv)

    missing_for_yes = [
        flag for flag, val in (
            ("--vault", args.vault),
            ("--base-url", args.base_url),
            ("--tunnel", args.tunnel),
            ("--github-client-id", args.github_client_id),
            ("--github-client-secret", args.github_client_secret),
            ("--github-username", args.github_username),
        ) if not val
    ]
    if args.yes and missing_for_yes:
        parser.error(f"--yes requires {', '.join(missing_for_yes)}")

    return run_remote_setup(
        vault=args.vault,
        base_url=args.base_url,
        tunnel=args.tunnel,
        github_client_id=args.github_client_id,
        github_client_secret=args.github_client_secret,
        github_username=args.github_username,
        github_user_id=args.github_user_id,
        remote_owner=args.remote_owner,
        yes=args.yes,
        probe=args.probe,
    )

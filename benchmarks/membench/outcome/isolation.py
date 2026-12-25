"""One disposable Exomem: a fresh vault and state root that no live service can share.

Every outcome suite starts its Exomem arms from here, so the pins live in one
place. The pins come from ``collection_ingest.mcp_session.isolated_env``; this
module adds the two that keep a hook or writer from reaching a running service.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from collection_ingest.mcp_session import isolated_env
from epistemic.journeys.f27_replay import PLUGIN_DIR, custom_instructions_block, environment_floor

from evermatter.env_compat import SETTING_PREFIXES

from . import billing

REPO_ROOT = Path(__file__).resolve().parents[3]

#: What a child must not inherit: the product's settings under every name it reads, and any other
#: legacy ``KB_*`` name. ``KB_`` alone missed ``EXOMEM_*``, which the product renames to ``EVERMATTER_*``.
_INHERITED_SETTING_PREFIXES = (*SETTING_PREFIXES, "KB_")

#: The actor model and effort every suite runs unless the operator names another.
ACTOR_MODEL = "claude-sonnet-5-5"
ACTOR_EFFORT = "high"

#: The prominence the plugin and its docs ship as the default. The documented block for it is
#: appended to the system prompt of an arm that plays Exomem as its users get it.
SHIPPED_PROMINENCE = "balanced"


def plugin_read_allow(plugin_dir: Path) -> str:
    """The permission rule that lets a skill read its own ``references/`` files in ``plugin_dir``.

    The plugin directory is readable and nothing else outside the workspace is. A protected-path
    disallow still wins over this allow.
    """
    return f"Read(/{plugin_dir}/**)"


#: The rule for this checkout's own plugin.
PLUGIN_READ_ALLOW = plugin_read_allow(PLUGIN_DIR)

#: Non-EXOMEM keys the server itself needs from the pins.
_SERVER_KEYS = frozenset(
    {
        "XDG_STATE_HOME",
        "PYTHONPATH",
        "PYTHONPYCACHEPREFIX",
        "HF_HUB_OFFLINE",
        "FASTMCP_CHECK_FOR_UPDATES",
        "FASTMCP_SHOW_SERVER_BANNER",
    }
)


def server_pins(
    root: Path, checkout: Path = REPO_ROOT, arm_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The environment a disposable server needs, and nothing inherited: vault and state under ``root``.

    The product is ``checkout`` (this one by default), which ``PYTHONPATH`` puts on the path. A
    release is tested by running from a clean checkout of its tag. ``arm_env`` is one arm's own switch
    settings: the only Exomem settings that reach it besides these pins, applied last.
    """
    state = root / "exomem-state"
    pins = isolated_env(
        state=state,
        vault=root / "vault",
        server_root=checkout,
        extra={
            # No service credential and a private lease coordinator: nothing reaches a running service.
            "EVERMATTER_SERVICE_ENV": str(state / "no-service.env"),
            "EVERMATTER_LEASE_COORDINATOR_DB": str(state / "lease-coordinator.sqlite"),
        },
    )
    pins = {k: v for k, v in pins.items() if k.startswith("EVERMATTER_") or k in _SERVER_KEYS}
    return {**pins, **(arm_env or {})}


#: The Claude Code CLI's documented variable for a subscription's long-lived OAuth token (``claude setup-token``).
OAUTH_TOKEN_VARIABLE = "CLAUDE_CODE_OAUTH_TOKEN"


def child_env(
    root: Path, checkout: Path = REPO_ROOT, arm_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """This process's environment without any inherited Exomem setting, plus the pins and ``arm_env``.

    The product's own processes get it, so it leaves out the login that only the actor and the judge need.
    """
    base = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(_INHERITED_SETTING_PREFIXES) and k != OAUTH_TOKEN_VARIABLE
    }
    return {**base, **server_pins(root, checkout, arm_env)}


def claude_env() -> tuple[dict[str, str], tuple[str, ...]]:
    """The environment of every Claude actor and judge: no Exomem or KB setting, no nested-session marker,
    and the credential the run's billing declaration allows (``billing.claude_session_env``).

    Returns the names the nested-session strip removed, so a run record can state them.
    Claude Code's own auto memory would be a second, unmeasured store in every arm.
    """
    floor, removed = environment_floor(os.environ)
    env = billing.claude_session_env(
        {k: v for k, v in floor.items() if not k.startswith(_INHERITED_SETTING_PREFIXES)}
    )
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    # The nested-session strip drops every CLAUDE_CODE_ name, this credential too. A host with no login, such as a
    # CI runner, signs the subscription in through it, so a subscription run keeps it.
    token = os.environ.get(OAUTH_TOKEN_VARIABLE)
    if token and billing.declared() == billing.DEFAULT:
        env[OAUTH_TOKEN_VARIABLE] = token
    return env, removed


def hook_env(root: Path, session: str | None = None) -> dict[str, str]:
    """What the shipped Claude hooks inherit: the arm's own pins and hook home, no live service route.

    The hook keeps its cooldowns in the hook home. ``session`` gives one session its own home,
    for sessions that must each start from the hook's initial state.
    """
    pins = {k: v for k, v in server_pins(root).items() if k.startswith("EVERMATTER_")}
    home = root / "hook-home"
    pins["EVERMATTER_HOOK_HOME"] = str(home / session if session else home)
    pins["EVERMATTER_CAPTURE_NUDGE_HEADLESS"] = "1"  # the actor is a headless run that stands for a person's session
    return pins


def lay_instruction_block(
    path: Path, checkout: Path = REPO_ROOT, level: str = SHIPPED_PROMINENCE
) -> dict:
    """Write the documented custom-instruction block for ``level`` (the shipped prominence by default) to ``path``.

    Read out of the doc that ``checkout`` publishes it in at run time, so the arm cannot drift from
    what users are told. Returns the record a manifest keeps: the prominence, where it was read, its digest.
    """
    block, citation = custom_instructions_block(level, checkout)
    path.write_text(block, encoding="utf-8")
    return {
        "prominence": level,
        "source": citation,
        "sha256": hashlib.sha256(block.encode()).hexdigest(),
    }


def product_version(root: Path) -> str:
    """``exomem --version`` as this checkout reports it, run under the pins."""
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "evermatter", "--version"],
        env=child_env(root),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if done.returncode != 0:
        raise SystemExit(
            f"{sys.executable} -m evermatter --version failed: {done.stderr.strip()[-300:]}"
        )
    return done.stdout.strip()


#: The layout of every arm's vault. Arms may be releases from before the `root` layout, which
#: make only `nested` vaults, and the incident cases name pages by their `nested` paths, so every
#: arm gets `nested` and the arms differ only in the product under test.
ARM_VAULT_LAYOUT = "nested"

#: ``init_vault`` with ``ARM_VAULT_LAYOUT`` where the arm's ``init_vault`` takes a layout; an older
#: arm takes none and makes that layout by default.
_INIT_VAULT = (
    "import inspect, sys; from pathlib import Path; from evermatter.init import init_vault; "
    "layout = {'vault_layout': sys.argv[2]} "
    "if 'vault_layout' in inspect.signature(init_vault).parameters else {}; "
    "init_vault(Path(sys.argv[1]), **layout)"
)


def fresh_vault(
    root: Path, checkout: Path = REPO_ROOT, arm_env: Mapping[str, str] | None = None
) -> Path:
    """Lay the starter scaffold that ``checkout`` ships into ``root/vault`` once, under the pins, as a `nested` vault."""
    vault = root / "vault"
    if not vault.exists():
        vault.mkdir(parents=True)
        subprocess.run(  # noqa: S603 - fixed argv
            [sys.executable, "-c", _INIT_VAULT, str(vault), ARM_VAULT_LAYOUT],
            env=child_env(root, checkout, arm_env),
            check=True,
            capture_output=True,
        )
    return vault


def mcp_server(
    root: Path,
    checkout: Path = REPO_ROOT,
    arm_env: Mapping[str, str] | None = None,
    *,
    instructionless: bool = False,
    surface: str | None = None,
) -> dict:
    """An ``--mcp-config`` server entry for the disposable Exomem of ``checkout`` under ``root``.

    ``instructionless`` starts the server through the skills-client launcher, which removes its
    initialize instructions; ``surface`` sets the ``EVERMATTER_SURFACE`` it serves.
    """
    from membench.skills_client import server_args

    fresh_vault(root, checkout, arm_env)
    return {
        "command": sys.executable,
        "args": [*(server_args() if instructionless else ["-m", "evermatter"]), "--transport", "stdio"],
        "env": {
            **server_pins(root, checkout, arm_env),
            **({"EVERMATTER_SURFACE": surface} if surface else {}),
        },
    }


# --------------------------------------------------------------------------
# Copies of an arm's vault and state.
# --------------------------------------------------------------------------

SERVER_EXIT_SECONDS = 60.0


def server_alive(root: Path) -> bool:
    """Whether any process still serves the state root under ``root`` (its environment names it)."""
    needle = f"EVERMATTER_STATE_ROOT={server_pins(root)['EVERMATTER_STATE_ROOT']}".encode()
    for env_file in Path("/proc").glob("[0-9]*/environ"):
        try:
            if needle in env_file.read_bytes().split(b"\0"):
                return True
        except OSError:
            continue
    return False


def copy_state(source: Path, target: Path) -> None:
    """Replace ``target``'s vault and state with a copy of ``source``'s, once no server holds either.

    Used to snapshot a compiled vault, to hand each f37 case its own copy, and to put a vault back
    before a retry. A state root of an older run may hold a bytecode cache, which is left out.
    """
    deadline = time.monotonic() + SERVER_EXIT_SECONDS
    while server_alive(source) or server_alive(target):
        if time.monotonic() > deadline:
            raise RuntimeError(f"an Exomem server still holds {source} or {target}; copy refused")
        time.sleep(1)
    for name in ("vault", "exomem-state"):
        shutil.rmtree(target / name, ignore_errors=True)
        shutil.copytree(
            source / name, target / name, symlinks=True, ignore=shutil.ignore_patterns("pycache")
        )

"""Which account pays for a session: a run condition that every result records, never a defect.

The same model answers through a subscription login and through API credits, so a run may use
either. It declares which one it expects, and a session that reports the other is a harness
fault (``faults.init_faults``): one run never mixes sources by accident. The declaration also decides
the environment (``claude_session_env``), and a report opens with one line that sets the declared source
against the sources its sessions reported (``line``).
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path

#: The variable that makes the CLI bill API credits instead of the login.
KEY_VARIABLE = "ANTHROPIC_API_KEY"

#: Credentials the CLI ranks above both billing sources this runner declares, so an inherited one
#: would decide who pays (Claude Code's authentication precedence: cloud-provider switches, then a
#: bearer token, then a named Anthropic profile). Every session drops them here, whatever else
#: strips the environment first. An ``apiKeyHelper`` setting is not in the environment; the init
#: event's ``apiKeySource`` check still refuses it.
OVERRIDING_CREDENTIAL_VARIABLES: tuple[str, ...] = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_PROFILE",
)

#: The declaration: the billing name that this run's sessions must report. Absent means subscription.
ENV_VAR = "EVERMATTER_OUTCOME_BILLING"

#: How a credit run supplies its key: inherited environment or a managed launcher.
CREDIT_AUTH_ENV_VAR = "EVERMATTER_OUTCOME_CREDIT_AUTH"

#: Billing name -> the ``apiKeySource`` that a session on it reports. The CLI fixes these values:
#: ``none`` for a subscription login, and the key's variable name when ``ANTHROPIC_API_KEY`` pays
#: (the CLI's ``init`` event reports ``apiKeySource``; ``benchmarks/import_guidance`` records it and
#: reads ``none`` as a subscription login). It is a closed set; any other value stays a fault.
KEY_SOURCES = {"subscription": "none", "credits": KEY_VARIABLE}
DEFAULT = "subscription"
#: What a source outside the set, or none at all, is called in a record.
UNKNOWN = "unknown"


#: The operator's launcher for sessions on API credits (``harness claude-credits run``). It picks the
#: enrolled account, supplies that account's key, caps the session's spend, and stops a session whose
#: ``apiKeySource`` is not the key. It owns print mode, the output format, the model, the budget and the
#: session id; ``--stream-json`` keeps the CLI's stdin protocol, so the caller writes its turns as before.
CREDIT_LAUNCHER = ("harness", "claude-credits", "run", "--account", "auto")


def credit_launcher_argv(
    *,
    model: str,
    budget_usd: float,
    reason: str,
    cwd: Path | None = None,
    account: str = CREDIT_LAUNCHER[4],
    executable: str | Path = CREDIT_LAUNCHER[0],
) -> list[str]:
    """The launcher's part of a credits session's command, up to ``--``; the caller appends its own CLI flags.

    ``account`` defaults to the launcher's own pick by pace; ``executable`` is the ``harness`` command.
    """
    return [
        str(executable),
        *CREDIT_LAUNCHER[1:4],
        account,
        "--model",
        model,
        "--budget",
        f"{budget_usd:g}",
        "--reason",
        reason,
        *(["--cd", str(cwd)] if cwd is not None else []),
        "--stream-json",
        "--",
    ]


def declare_credit_launcher() -> None:
    """Declare for this process that its sessions bill API credits through ``CREDIT_LAUNCHER``.

    A suite whose sessions always run on credits calls this before its first session. An explicit
    declaration of another source or transport refuses, because the run would bill one way and record another.
    """
    for name, value in ((ENV_VAR, "credits"), (CREDIT_AUTH_ENV_VAR, "launcher")):
        if os.environ.get(name, value) != value:
            raise SystemExit(f"this suite's sessions run on credits through the launcher; unset {name}")
        os.environ[name] = value


def declared(env: Mapping[str, str] | None = None) -> str:
    """The billing source this run expects; refuses a name outside ``KEY_SOURCES``."""
    name = (os.environ if env is None else env).get(ENV_VAR) or DEFAULT
    if name not in KEY_SOURCES:
        raise SystemExit(f"{ENV_VAR} is {name!r}; it takes {' or '.join(KEY_SOURCES)}")
    return name


def of_key_source(api_key_source: object) -> str:
    """The billing name for the ``apiKeySource`` a session reported, ``unknown`` for any other value."""
    by_value = {value: name for name, value in KEY_SOURCES.items()}
    return by_value.get(api_key_source, UNKNOWN) if isinstance(api_key_source, str) else UNKNOWN


def claude_session_env(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` as every Claude actor and judge session gets it: the declaration decides who pays.

    A subscription declaration drops ``ANTHROPIC_API_KEY``, so a shell that holds a key never bills it.
    Every declaration drops ``OVERRIDING_CREDENTIAL_VARIABLES``, which would outrank either source.
    Credits use the environment key by default. An explicit managed launcher supplies its own key
    after this boundary, so the runner drops any inherited key and still declares credits.
    """
    name = declared()
    credit_auth = os.environ.get(CREDIT_AUTH_ENV_VAR) or "environment"
    # These are the two credential transports this runner implements, not user vocabulary.
    if credit_auth not in ("environment", "launcher"):
        raise SystemExit(f"{CREDIT_AUTH_ENV_VAR} is {credit_auth!r}; it takes environment or launcher")
    dropped = {KEY_VARIABLE, *OVERRIDING_CREDENTIAL_VARIABLES}
    out = {k: v for k, v in env.items() if k not in dropped}
    if KEY_SOURCES[name] == KEY_VARIABLE and credit_auth == "environment":
        if not env.get(KEY_VARIABLE):
            raise SystemExit(
                f"the run declares {ENV_VAR}={name}, but {KEY_VARIABLE} is not set: "
                f"export {KEY_VARIABLE} (a Console org's key), or declare {ENV_VAR}={DEFAULT}"
            )
        out[KEY_VARIABLE] = env[KEY_VARIABLE]
    return out


def require_billing_env(env: Mapping[str, str]) -> None:
    """Refuse, before the first session, a declaration that the environment cannot pay for."""
    claude_session_env(env)


def judge_line(judge: Mapping[str, object] | None) -> str | None:
    """The report's line on the judge's billing when it was inferred, not recorded; None otherwise."""
    if judge and judge.get("billing_inferred"):
        return (
            f"judge billing: {judge.get('billing')} (inferred; recorded before billing was checked)."
        )
    return None


def line(declared_name: str | None, observed: list[str]) -> str:
    """The report's billing line: the declared source against the sources the run's sessions reported."""
    seen = ", ".join(observed) or UNKNOWN
    if not declared_name:
        return f"billing: declared source unknown; sessions reported {seen}."
    if observed == [declared_name]:
        return f"billing: {declared_name}, as declared."
    if not observed or UNKNOWN in observed:
        return (
            f"billing: declared {declared_name}; sessions reported {seen}, "
            "so some session's source is unknown. Read the figures as unverified."
        )
    return (
        f"billing: declared {declared_name}; sessions reported {seen}. "
        "The observed sources differ from the declaration: read the figures as a run condition."
    )


#: The flags `harness claude-credits run` sets itself and refuses from its caller: closed CLI tokens, each with
#: whether it takes a value. The launcher keeps the session's model, output format and persistence.
_LAUNCHER_OWNED = {"--output-format": True, "--verbose": False, "--model": True,
                   "--no-session-persistence": False}


def launches() -> bool:
    """Whether this run declares credits paid through the managed launcher (``harness claude-credits``)."""
    return declared() == "credits" and os.environ.get(CREDIT_AUTH_ENV_VAR) == "launcher"


def launched_turn(argv: Sequence[str], prompt: str, model: str, cwd, env: Mapping[str, str],
                  timeout: float) -> subprocess.CompletedProcess:
    """One single-turn print session, ``argv`` as the turn builder made it, played through the credits launcher.

    The launcher picks the account, holds the key and keeps the spending ledger; it takes the user turn on stdin
    and relays the CLI's own stream. ``EVERMATTER_OUTCOME_CREDIT_BUDGET`` is each session's spending cap in USD.
    """
    budget = os.environ.get("EVERMATTER_OUTCOME_CREDIT_BUDGET")
    if not budget:
        raise SystemExit("a launcher credit run needs EVERMATTER_OUTCOME_CREDIT_BUDGET, each session's cap in USD")
    # The turn builder writes `CLI -p PROMPT FLAGS...`; the launcher is the CLI and takes the prompt on stdin.
    if list(argv[1:3]) != ["-p", prompt]:
        raise RuntimeError("the turn builder's argv no longer starts with -p PROMPT")
    flags, rest = [], list(argv[3:])
    while rest:
        token = rest.pop(0)
        if token in _LAUNCHER_OWNED:
            if _LAUNCHER_OWNED[token]:
                rest.pop(0)
            continue
        flags.append(token)
    command = ["harness", "claude-credits", "run", "--account", os.environ.get("EVERMATTER_OUTCOME_CREDIT_ACCOUNT", "auto"),
               "--model", model, "--budget", budget, "--reason", "membench incident session", "--cd", str(cwd),
               "--stream-json", "--", *flags]
    lines: list[str] = []
    # stderr goes to a file: a pipe nobody reads while stdout streams could fill and stall the CLI.
    with tempfile.TemporaryFile(mode="w+") as errors:
        process = subprocess.Popen(command, cwd=cwd, env=dict(env), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=errors, text=True)
        # The stream loop below blocks on each line, so the session deadline ends the process from a timer.
        # terminate() lets the launcher close its native CLI; kill() follows only if it does not exit.
        expired = threading.Event()

        def end_session() -> None:
            expired.set()
            process.terminate()

        deadline = threading.Timer(timeout, end_session)
        deadline.start()
        message = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}}
        try:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            # The launcher keeps the session open for another turn; the turn ends at the CLI's `result` event.
            for line in process.stdout:
                lines.append(line)
                if line.startswith("{") and json.loads(line).get("type") == "result":
                    break
            process.stdin.close()
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            expired.set()
            process.terminate()
        except (OSError, ValueError):
            process.terminate()
        finally:
            deadline.cancel()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        errors.seek(0)
        stderr = errors.read()
    if expired.is_set():
        # The same signal the direct path raises, so the runner scores a stalled session as a harness fault.
        raise subprocess.TimeoutExpired(command, timeout, output="".join(lines), stderr=stderr)
    return subprocess.CompletedProcess(command, process.returncode, "".join(lines), stderr)

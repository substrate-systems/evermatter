#!/usr/bin/env python
"""Run the installed Evermatter stdio journey on Windows or Linux."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path

import anyio
from anyio.streams.text import TextReceiveStream
from mcp import ClientSession, MCPError, types
from mcp.os.win32.utilities import (
    close_process_job,
    create_windows_process,
    terminate_windows_process_tree,
)
from mcp.shared.message import SessionMessage

REPO_ROOT = Path(__file__).resolve().parents[1]
ORIGINAL_WORD = "quillfeather"
EDITED_WORD = "brindlequartz"
STOP_SECONDS = 10
CALL_SECONDS = 120
OUTPUT_TAIL = 1500
LOG_TAIL = 4000
ROLLBACK_ERROR = "BATCH_ROLLBACK_INCOMPLETE"
MODEL_FLAGS = {
    "EVERMATTER_DISABLE_EMBEDDINGS": "1",
    "EVERMATTER_DISABLE_CLIP": "1",
    "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
    "EVERMATTER_DISABLE_WARMUP": "1",
}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget-seconds", type=int, default=300)
    args = parser.parse_args(argv)
    if args.budget_seconds <= 0:
        parser.error("--budget-seconds must be positive")
    return args


def installed_executable(venv: Path, platform: str) -> Path:
    return (
        venv / "Scripts" / "evermatter.exe" if platform == "win32" else venv / "bin" / "evermatter"
    )


def step_line(name: str, seconds: float, *, error: str | None = None) -> str:
    if error is None:
        return f"step {name}: ok {seconds:.2f}"
    if ROLLBACK_ERROR not in error:
        error = " ".join(error.split())
        if len(error) > 1600:
            error = error[:1597] + "..."
    return f"step {name}: FAILED {error}"


class Journey:
    def __init__(self, budget_seconds: int) -> None:
        self.deadline = time.monotonic() + budget_seconds
        self.start("install")

    def start(self, name: str) -> None:
        self.name = name
        self.started = time.monotonic()

    def passed(self) -> None:
        print(step_line(self.name, time.monotonic() - self.started), flush=True)

    def remaining(self) -> float:
        if (seconds := self.deadline - time.monotonic()) <= 0:
            raise TimeoutError("journey budget expired")
        return seconds

    def call_limit(self) -> float:
        """One call's time, so that a call that hangs leaves time to show the logs."""
        return min(CALL_SECONDS, self.remaining())


def _product_env(root: Path, executable: Path) -> dict[str, str]:
    home = root / "home"
    home.mkdir()
    # Keep real client executables and config out of the headless setup.
    system = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT")
        if key in os.environ
    }
    system_path = (
        str(Path(system["SYSTEMROOT"]) / "System32") if "SYSTEMROOT" in system else os.defpath
    )
    return {
        **system,
        **MODEL_FLAGS,
        "PATH": os.pathsep.join((str(executable.parent), system_path)),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(home / "roaming"),
        "LOCALAPPDATA": str(home / "local"),
        "PROGRAMDATA": str(home / "programdata"),
        "TMPDIR": str(root),
        "TEMP": str(root),
        "TMP": str(root),
        "EVERMATTER_VAULT_PATH": str(root / "vault"),
        "EVERMATTER_CONFIG_PATH": str(root / "config.json"),
        "EVERMATTER_STATE_ROOT": str(root / "state"),
        "EVERMATTER_LOG_DIR": str(root / "logs"),
        "FASTMCP_HOME": str(root / "fastmcp"),
        "FASTMCP_CHECK_FOR_UPDATES": "off",
        "PYTHONUTF8": "1",
    }


def _tail(text: str, limit: int = OUTPUT_TAIL) -> str:
    return text if len(text) <= limit or ROLLBACK_ERROR in text else "..." + text[-limit:]


def _print_product_logs(root: Path) -> None:
    """Show what the server last did: the end of each product log."""
    for log in sorted(path for path in (root / "logs").rglob("*") if path.is_file()):
        try:
            text = _tail(log.read_text(encoding="utf-8", errors="replace"), LOG_TAIL)
        except OSError as error:  # the server may rotate or hold it; the first failure still counts
            text = f"(unreadable: {error})"
        print(f"{log.name} tail:\n{text}", file=sys.stderr, flush=True)


def _kill_tree(process: subprocess.Popen) -> None:
    """End a timed-out command and every process it started, so none holds the journey past its budget."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=STOP_SECONDS,
            check=False,
        )
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, 9)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=STOP_SECONDS)


def _run(command: list[str], cwd: Path, env: dict[str, str], journey: Journey) -> str:
    # Output goes to files, not pipes, so a descendant that keeps a pipe open cannot hold the journey.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        journey.remaining()  # raises before anything starts once the budget is spent
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=os.name != "nt",
        )
        try:
            returncode = process.wait(timeout=max(0.0, journey.deadline - time.monotonic()))
        except subprocess.TimeoutExpired as expired:
            _kill_tree(process)
            out.seek(0)
            err.seek(0)
            raise subprocess.TimeoutExpired(command, expired.timeout, out.read(), err.read()) from None
        except BaseException:
            _kill_tree(process)
            raise
        out.seek(0)
        err.seek(0)
        stdout = out.read().decode("utf-8", "replace")
        stderr = err.read().decode("utf-8", "replace")
    result = subprocess.CompletedProcess(command, returncode, stdout, stderr)
    if result.returncode:
        output = result.stdout + result.stderr
        if ROLLBACK_ERROR not in output:
            output = result.stdout[-650:] + result.stderr[-650:]
        raise RuntimeError(
            f"{Path(command[0]).name} {command[1]} exited {result.returncode}\n{output}"
        )
    return stdout


def printed_client_entry(output: str) -> dict:
    """The server entry that setup prints for a person to paste where it finds no client to register with."""
    start = re.search(r'\{\s*"mcpServers"', output)
    if start is None:
        raise RuntimeError(f"setup printed no client configuration\n{_tail(output)}")
    (entry,) = json.JSONDecoder().raw_decode(output, start.start())[0]["mcpServers"].values()
    return entry


async def _stop_server(process, windows: bool, journey: Journey) -> None:
    try:
        with suppress(OSError, anyio.BrokenResourceError, anyio.ClosedResourceError):
            await process.stdin.aclose()
        with anyio.move_on_after(min(STOP_SECONDS, max(0, journey.deadline - time.monotonic()))):
            status = await process.wait()
            if status:
                raise RuntimeError(f"server exited with status {status}")
            return
        if windows:
            await terminate_windows_process_tree(process)
        else:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, 9)  # its workers too, or one can hold the output open
        with anyio.fail_after(STOP_SECONDS):
            await process.wait()
        raise TimeoutError("server did not exit after its stdin closed and was killed")
    finally:
        if windows:
            close_process_job(process)


@asynccontextmanager
async def _server(entry: dict, root: Path, env: dict[str, str], journey: Journey):
    command, args, env = entry["command"], entry["args"], {**env, **entry["env"]}
    windows = sys.platform == "win32"
    with (root / "server.stderr").open("ab") as stderr:
        if windows:
            process = await create_windows_process(command, args, env, stderr, root)
        else:
            process = await anyio.open_process(
                [command, *args], env=env, stderr=stderr, cwd=root, start_new_session=True
            )

        incoming, read_stream = anyio.create_memory_object_stream(0)
        write_stream, outgoing = anyio.create_memory_object_stream(0)

        async def read_stdout() -> None:
            async with incoming:
                pending = ""
                async for chunk in TextReceiveStream(process.stdout, encoding="utf-8"):
                    lines = (pending + chunk).split("\n")
                    pending = lines.pop()
                    for line in lines:
                        if read_stream.statistics().open_receive_streams:
                            message = types.jsonrpc_message_adapter.validate_json(
                                line, by_name=False
                            )
                            with suppress(anyio.BrokenResourceError):
                                await incoming.send(SessionMessage(message))

        async def write_stdin() -> None:
            async with outgoing:
                async for message in outgoing:
                    line = message.message.model_dump_json(by_alias=True, exclude_unset=True)
                    await process.stdin.send((line + "\n").encode("utf-8"))

        # The SDK handles MCP. Owning the process also lets the journey check its exit status.
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(read_stdout)
            tasks.start_soon(write_stdin)
            try:
                async with ClientSession(read_stream, write_stream) as client:
                    with anyio.fail_after(journey.call_limit()):
                        await client.initialize()
                    yield client
            finally:
                first_error = sys.exception()
                if first_error is not None:
                    with suppress(OSError):
                        _print_product_logs(root)
                read_stream.close()
                write_stream.close()
                try:
                    with anyio.CancelScope(shield=True):
                        await _stop_server(process, windows, journey)
                except Exception as error:  # noqa: BLE001 - preserve the original step failure
                    if first_error is None:
                        raise
                    first_error.add_note(f"Server cleanup: {error}")
                finally:
                    tasks.cancel_scope.cancel()


async def _call(client: ClientSession, name: str, arguments: dict, timeout: float) -> dict:
    with anyio.fail_after(timeout):
        result = await client.call_tool(name, arguments)
    data = result.structured_content
    if isinstance(data, dict):
        data = data.get("result", data)
    if result.is_error or not isinstance(data, dict):
        text = "\n".join(block.text for block in result.content if isinstance(block, types.TextContent))
        if ROLLBACK_ERROR in text:
            raise RuntimeError(text)
        raise RuntimeError(f"{name} returned {result.model_dump_json(by_alias=True)}")
    return data


async def _found(client: ClientSession, word: str, ref: str, timeout: float) -> bool:
    data = await _call(
        client, "search_memory", {"query": word, "options": {"mode": "keyword"}}, timeout
    )
    hits = data.get("hits")
    if not isinstance(hits, list):
        raise RuntimeError(f"search_memory did not return hits: {data!r}")
    return any(hit.get("ref") == ref for hit in hits)


async def _exercise(entry: dict, root: Path, env: dict[str, str], journey: Journey) -> None:
    async with AsyncExitStack() as servers:
        journey.start("connect")
        client = await servers.enter_async_context(_server(entry, root, env, journey))
        journey.passed()

        journey.start("save")
        observation = f"The {ORIGINAL_WORD} marks this page."
        saved = await _call(
            client,
            "create_note",
            {
                "title": f"{ORIGINAL_WORD} note",
                "content": f"## Observations\n\n- [finding] {observation}\n",
                "type": "insight",
                "unlinked_reason": "This is the first note in a fresh vault.",
                "detail": "full",
            },
            journey.call_limit(),
        )
        diagnostics = saved.get("diagnostics", {})
        receipt = diagnostics.get("operational", {})
        if receipt.get("status") != "committed" or receipt.get("mutated") is not True:
            raise RuntimeError(f"create_note did not commit: {saved!r}")
        ref, path = diagnostics.get("ref"), diagnostics.get("path")
        if not ref or not path:
            raise RuntimeError(f"create_note did not identify the saved note: {saved!r}")
        vault = root / "vault"
        page = (vault / path).resolve()
        if not page.is_relative_to(vault) or not page.is_file():
            raise RuntimeError(f"create_note did not return a note in the vault: {saved!r}")
        journey.passed()

        journey.start("find")
        if not await _found(client, ORIGINAL_WORD, ref, journey.call_limit()):
            raise RuntimeError("search did not find the new note")
        journey.passed()

        journey.start("restart")
        await servers.aclose()
        client = await servers.enter_async_context(_server(entry, root, env, journey))
        if not await _found(client, ORIGINAL_WORD, ref, journey.call_limit()):
            raise RuntimeError("search did not find the note after restarting the server")
        journey.passed()

        journey.start("external-edit")
        original = page.read_text(encoding="utf-8")
        if observation not in original:
            raise RuntimeError("the saved file is missing the observation to edit")
        page.write_text(
            original.replace(observation, f"The {EDITED_WORD} marks this page.", 1),
            encoding="utf-8",
        )
        edit_deadline = time.monotonic() + min(45, journey.remaining())
        while (remaining := edit_deadline - time.monotonic()) > 0:
            if await _found(client, EDITED_WORD, ref, remaining):
                break
            await anyio.sleep(min(0.25, max(0, edit_deadline - time.monotonic())))
        else:
            raise TimeoutError("search did not find the external edit before its deadline")
        journey.passed()

        journey.start("stop")
    journey.passed()


def _failure_text(error: BaseException) -> str:
    if isinstance(error, BaseExceptionGroup):
        # The clean-up adds its own failure as a note on the group.
        return "\n".join((*map(_failure_text, error.exceptions), *getattr(error, "__notes__", ())))
    if isinstance(error, MCPError) and error.data is not None:
        return f"{error}\n{error.data}"
    if isinstance(error, subprocess.TimeoutExpired):
        # `subprocess.run` with an encoding may attach text, bytes or nothing to the timeout.
        output = "".join(
            part.decode("utf-8", "replace") if isinstance(part, bytes) else part or ""
            for part in (error.stdout, error.stderr)
        )
        if output:
            return f"timed out after {error.timeout:.0f} s: {_tail(output)}"
    return "\n".join((str(error) or type(error).__name__, *getattr(error, "__notes__", ())))


def main(argv: list[str] | None = None) -> int:
    journey = Journey(parse_args(argv).budget_seconds)
    with tempfile.TemporaryDirectory(prefix="evermatter-journey-") as temporary:
        root = Path(temporary).resolve()
        try:
            dist = root / "dist"
            install_env = {**os.environ, **MODEL_FLAGS}
            _run(
                ["uv", "build", "--wheel", "--out-dir", str(dist)], REPO_ROOT, install_env, journey
            )
            wheels = list(dist.glob("*.whl"))
            if len(wheels) != 1:
                raise RuntimeError("uv build did not produce exactly one wheel")
            venv = root / "venv"
            executable = installed_executable(venv, sys.platform)
            python = executable.with_name("python.exe" if sys.platform == "win32" else "python")
            _run(["uv", "venv", "--python", sys.executable, str(venv)], root, install_env, journey)
            _run(
                ["uv", "pip", "install", "--python", str(python), str(wheels[0])],
                root,
                install_env,
                journey,
            )
            journey.passed()

            journey.start("setup")
            env = _product_env(root, executable)
            # The server learns the vault only from what setup tells the client, as it does for a person.
            vault = env.pop("EVERMATTER_VAULT_PATH")
            entry = printed_client_entry(
                _run([str(executable), "setup", "--yes", "--vault", vault], root, env, journey)
            )
            journey.passed()
            anyio.run(_exercise, entry, root, env, journey)
        except Exception as error:  # noqa: BLE001 - turn the first failure into the CI result
            print(step_line(journey.name, 0, error=_failure_text(error)), flush=True)
            stderr = root / "server.stderr"
            log = stderr.read_text(encoding="utf-8", errors="replace") if stderr.exists() else ""
            print("server stderr tail:", file=sys.stderr, flush=True)
            print(log if ROLLBACK_ERROR in log else log[-4000:] or "(empty)", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

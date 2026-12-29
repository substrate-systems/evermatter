"""Run the packaged upload block as an agent does: the built skill text, a private file, one run command.

The block and its run command come from the scaffold reference through the same fill that every edition goes
through, so a test that runs them proves the shipped text. `Sandbox` is the agent's shell: its own HOME and TMPDIR,
and an `sh` that is the shell under test.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from markdown_it import MarkdownIt

from evermatter import package_skills, upload_block, upload_sessions

SOURCE = package_skills._SKILL_SRC / "references" / "upload-block.md"
#: The words the two run commands carry where an agent puts the reply's values.
URL_WORD, TICKET_WORD, FILE_WORD = "'URL'", "'TICKET'", "'/absolute/path/of/the/file'"
SHA256_WORD = "'sha256:SHA256'"


def built(change: tuple[str, str] | None = None) -> str:
    """The reference as a build writes it: constants and digest filled. `change` makes it another version's."""
    text = SOURCE.read_text(encoding="utf-8")
    if change is not None:
        assert text.count(change[0]) == 1, change[0]
        text = text.replace(*change)
    return package_skills.render_shipped_markdown(text)


def _command_with(markdown: str, word: str) -> str:
    """The one command of the reference's plain `sh` fences that carries `word`."""
    found = [token.content.strip() for token in MarkdownIt().parse(markdown)
             if token.type == "fence" and token.info.strip() == "sh" and word in token.content]
    assert len(found) == 1, found
    return found[0]


def run_command(markdown: str) -> str:
    """The skill's run command for a file to send."""
    return _command_with(markdown, FILE_WORD)


def fetch_command(markdown: str) -> str:
    """The skill's run command for a saved file to fetch."""
    return _command_with(markdown, SHA256_WORD)


class Sandbox:
    """An agent's shell: it copies the block to its private file once, then runs the run command with values."""

    def __init__(self, tmp_path: Path, shell: str = "sh") -> None:
        self.shell = shell
        self.exe = shutil.which(shell)
        self.home = tmp_path / "home"
        self.tmp = tmp_path / "sandbox-tmp"
        self.tools = tmp_path / "tools"
        for folder in (self.home, self.tmp, self.tools, tmp_path / f"{shell}-bin"):
            folder.mkdir(exist_ok=True)
        shim = tmp_path / f"{shell}-bin" / "sh"
        if not shim.exists():
            shim.symlink_to(shutil.which(shell) or shutil.which("sh"))
        self.shims = shim.parent
        self.markdown = built()

    @property
    def block_file(self) -> Path:
        """The private file that this skill's run command reads."""
        name = re.search(r'f="\$HOME/\.evermatter/([^"/]+)"', run_command(self.markdown))
        assert name, self.markdown
        return self.home / ".evermatter" / name.group(1)

    def install(self, text: str | None = None, *, newline: str = "\n") -> Path:
        """What the agent does on first use: the private folder, then the block's text into its file."""
        self.block_file.parent.mkdir(mode=0o700, exist_ok=True)
        block = upload_block.block(self.markdown) if text is None else text
        self.block_file.write_bytes(block.replace("\n", newline).encode())
        return self.block_file

    def command(self, url: str, ticket: str, file: Path, *more: str) -> str:
        """The run command with the values in single quotes, as the skill tells the agent to write it."""
        command = run_command(self.markdown)
        words = " ".join(shlex.quote(word) for word in (str(file), *more))
        for word, value in ((URL_WORD, shlex.quote(url)), (TICKET_WORD, shlex.quote(ticket)), (FILE_WORD, words)):
            assert word in command
            command = command.replace(word, value)
        return command

    def _env(self, extra_path: Path | None, only_path: str | None) -> dict[str, str]:
        path = only_path if only_path is not None else os.pathsep.join(
            str(p) for p in (extra_path, self.shims, os.environ["PATH"]) if p is not None)
        return {**os.environ, "HOME": str(self.home), "TMPDIR": str(self.tmp), "PATH": path}

    def run(self, command: str, *, timeout: int = 180, extra_path: Path | None = None,
            only_path: str | None = None, stdin: bool = False) -> tuple[int, str]:
        """Run the command as the agent's shell tool does: as one `-c` argument, or fed through stdin when `stdin`.

        A client that passes the command in its own shell's arguments shows the whole command, ticket included, to a
        process listing; a client that feeds it through stdin does not.
        """
        argv, given = ([self.exe], command) if stdin else ([self.exe, "-c", command], None)
        done = subprocess.run(argv, input=given, capture_output=True, text=True, timeout=timeout,
                              env=self._env(extra_path, only_path))
        return done.returncode, done.stdout + done.stderr

    def start(self, command: str, *, extra_path: Path | None = None) -> subprocess.Popen:
        """A run that goes on while the test does something else; read it with `communicate`."""
        return subprocess.Popen([self.exe, "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                env=self._env(extra_path, None))

    def send(self, reply: dict, file: Path, *more: str, extra_path: Path | None = None,
             stdin: bool = False) -> tuple[int, str]:
        """Run the block on a reply's `send` values; `more` is the lane and the name of a ticket that has a lane."""
        if not self.block_file.exists():
            self.install()
        send = reply["send"]
        return self.run(self.command(send["url"], send["ticket"], file, *more), extra_path=extra_path, stdin=stdin)

    def fetch(self, url: str, ticket: str, sha256: str, **how) -> tuple[int, str]:
        """Run the block on the `fetch` values and the digest of a download reply; `how` goes to `run`."""
        if not self.block_file.exists():
            self.install()
        command = fetch_command(self.markdown)
        for word, value in ((URL_WORD, url), (TICKET_WORD, ticket), (SHA256_WORD, f"sha256:{sha256}")):
            assert command.count(word) == 1
            command = command.replace(word, shlex.quote(value))
        return self.run(command, **how)

    def record(self, ticket: str) -> Path:
        """The private folder that the block keeps for a ticket."""
        import hashlib

        return self.tmp / ("evermatter-send-" + hashlib.sha256(ticket.encode()).hexdigest())


class Wire:
    """An ASGI app that notes each request and answers chosen routes itself, in front of the real server.

    `log` holds `(method, route)` per request, where a session's own path reads `session`. `answers` maps such a pair to
    `(status, headers, body)`; the app answers it without calling the server, so a test can stand for a server that
    refuses a route.
    """

    SESSION = "session"

    def __init__(self, app) -> None:
        self.app = app
        self.log: list[tuple[str, str]] = []
        self.answers: dict[tuple[str, str], tuple[int, dict, bytes]] = {}

    def count(self, method: str, route: str) -> int:
        return self.log.count((method, route))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        route = self.SESSION if path.startswith(upload_sessions.SESSIONS_PATH + "/") else path
        self.log.append((scope["method"], route))
        if (scope["method"], route) not in self.answers:
            return await self.app(scope, receive, send)
        status, headers, body = self.answers[scope["method"], route]
        # Read the request first, as a server that refuses after reading does.
        while (await receive()).get("more_body"):
            pass
        await send({"type": "http.response.start", "status": status,
                    "headers": [(k.lower().encode(), v.encode()) for k, v in {"content-length": str(len(body)), **headers}.items()]})
        await send({"type": "http.response.body", "body": body})


def curl_wrapper(tools: Path, script: str) -> Path:
    """A `curl` on PATH that runs `script` (with "$@" as curl's arguments) before it hands over to the real one."""
    tools.mkdir(exist_ok=True)
    wrapper = tools / "curl"
    wrapper.write_text(f'#!/bin/sh\n{script}\nexec "{shutil.which("curl")}" "$@"\n')
    wrapper.chmod(0o755)
    return tools

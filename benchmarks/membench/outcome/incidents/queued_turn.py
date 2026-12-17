"""One Claude Code turn that a second user message reaches while the agent is still working on it.

Claude Code takes a user message that arrives on stdin mid-turn into the same turn: it queues the message and
delivers it before the agent's next step, so one ``result`` event covers both. A case turn ``{"prompt",
"queued"}`` plays that way: one process, the prompt first, then ``queued["text"]`` as a second stream-json user
message ``delay_seconds`` after the trigger (the sibling Stop hook's marker, or the process start).

The turn is played as one session process, so it can be resumed by id for the turns that follow. Whether the
message really was taken mid-turn is not assumed: ``queued_delivered`` reads the session transcript.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

#: Seconds between looks at the trigger marker. The marker is a file the sibling hook writes.
POLL_SECONDS = 0.2


def _user_message(text: str) -> str:
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"


def _is_result(line: str) -> bool:
    try:
        event = json.loads(line)
    except ValueError:
        return False
    return isinstance(event, dict) and event.get("type") == "result"


def play_queued_turn(
    argv: Sequence[str],
    *,
    prompt: str,
    queued: Mapping,
    marker: Path | None,
    env: Mapping[str, str],
    cwd: Path,
    timeout: float,
) -> tuple[subprocess.CompletedProcess, dict]:
    """Run ``argv`` (a ``--input-format stream-json`` turn), send the prompt, then the queued message.

    Returns the finished process, in the shape ``subprocess.run`` gives, and what happened to the queued
    message: ``queued_sent`` (it was written while no result had arrived) and ``result_events`` (how many
    results the process reported; a second one means the message ran as a turn of its own). A process that
    outlives ``timeout`` is killed and raises ``subprocess.TimeoutExpired``, as a plain turn does.
    """
    process = subprocess.Popen(  # noqa: S603 - argv from the shared turn builder
        list(argv),
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout: list[str] = []
    stderr: list[str] = []
    first_result = threading.Event()

    def read_stdout() -> None:
        for line in process.stdout:
            stdout.append(line)
            if _is_result(line):
                first_result.set()

    readers = [
        threading.Thread(target=read_stdout, daemon=True),
        threading.Thread(target=lambda: stderr.extend(process.stderr), daemon=True),
    ]
    for reader in readers:
        reader.start()

    deadline = time.monotonic() + timeout

    def send(text: str) -> None:
        try:
            process.stdin.write(_user_message(text))
            process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass  # the process ended first; its exit code and stream say why

    sent = False
    send(prompt)
    # A trigger that never comes (the sibling hook never blocked) ends with the turn: no message is sent late.
    while not first_result.is_set() and time.monotonic() < deadline:
        if queued["after"] == "start" or (marker is not None and marker.exists()):
            if not first_result.wait(queued["delay_seconds"]):
                send(queued["text"])
                sent = True
            break
        first_result.wait(POLL_SECONDS)
    # The result is what the person waits for: closing stdin then lets the process finish and exit.
    first_result.wait(max(0.0, deadline - time.monotonic()))
    try:
        process.stdin.close()
    except OSError:
        pass
    try:
        process.wait(timeout=max(1.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        for reader in readers:
            reader.join(timeout=5)
        raise subprocess.TimeoutExpired(list(argv), timeout, output="".join(stdout), stderr="".join(stderr)) from None
    for reader in readers:
        reader.join(timeout=5)
    done = subprocess.CompletedProcess(list(argv), process.returncode, "".join(stdout), "".join(stderr))
    results = sum(1 for line in stdout if _is_result(line))
    return done, {"queued_sent": sent, "result_events": results}


def delivered_mid_turn(transcript: Path | None, text: str) -> bool | None:
    """Whether Claude Code took ``text`` into the running turn, from the session transcript it keeps.

    A message taken mid-turn is recorded as a ``queued_command`` attachment of that turn; one that waited
    for the turn to end is an ordinary user message of the next. None when the transcript cannot be read.
    """
    if transcript is None or not transcript.is_file():
        return None
    delivered = False
    try:
        for line in transcript.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            attachment = event.get("attachment") if isinstance(event, dict) else None
            if (
                isinstance(attachment, dict)
                and attachment.get("type") == "queued_command"
                and isinstance(attachment.get("prompt"), str)
                and text in attachment["prompt"]
            ):
                delivered = True
    except OSError:
        return None
    return delivered


def session_transcript(env: Mapping[str, str], session_id: str, hint: str | None = None) -> Path | None:
    """The transcript of one session: the path a hook was given (``hint``), else the one under the session's Claude home.

    The Claude home is ``CLAUDE_CONFIG_DIR`` when the session's environment sets it, else ``~/.claude`` of its
    ``HOME``; the project directory below it is named after the work directory, so it is found by session id.
    """
    if hint and Path(hint).is_file():
        return Path(hint)
    home = env.get("CLAUDE_CONFIG_DIR") or str(Path(env.get("HOME") or Path.home()) / ".claude")
    found = sorted((Path(home) / "projects").glob(f"*/{session_id}.jsonl"))
    return found[0] if found else None


def queued_delivery(delivery: dict, text: str, env: Mapping[str, str], session_id: str, hint: str | None) -> tuple[bool | None, str | None]:
    """``(delivered mid-turn, why not)`` for one queued message: true with no reason, false or unknown with one."""
    if not delivery["queued_sent"]:
        return False, "the turn ended before the message's trigger came, so it was never sent"
    if delivery["result_events"] > 1:
        return False, "it ran as a turn of its own"
    taken = delivered_mid_turn(session_transcript(env, session_id, hint), text)
    if taken is None:
        return None, "the session transcript could not be read"
    return (True, None) if taken else (False, "the session transcript shows no queued message taken into the turn")

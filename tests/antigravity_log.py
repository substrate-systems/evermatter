"""A conversation as Antigravity logs it, for the tests of its hooks.

Each row has the fields and the fixed texts of a row that Antigravity CLI 1.6.3 wrote on 24 December 2026, with
invented content. The client does not document the format, so a new version of it is checked against its own log.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

ROOT = "00000000-0000-4000-8000-000000000001"
HELPER = "00000000-0000-4000-8000-000000000002"
LEAF = "00000000-0000-4000-8000-000000000003"

SYSTEM = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user. It is provided by the system as important "
    "information to pay attention to.\n\n<SYSTEM_MESSAGE>\n{}\n</SYSTEM_MESSAGE>"
)
RESTART = (
    "[Notice] All your subagents and background tasks have been stopped due to server restart. If you want a subagent "
    "to continue working, it needs to be revived by sending it a new message. If resuming work, please check on status "
    "and restart as needed."
)


def command(line: str) -> dict:
    return {"name": "run_command", "args": {"CommandLine": line, "WaitMsBeforeAsync": 500, "toolSummary": "Test"}}


def eager(tool: str, arguments: dict) -> dict:
    return {"name": f"mcp_evermatter_evermatter_{tool}", "args": {**arguments, "toolSummary": "Save"}}


def lazy(tool: str, arguments: dict, server: str = "evermatter_evermatter") -> dict:
    return {
        "name": "call_mcp_tool",
        "args": {"Arguments": arguments, "ServerName": server, "ToolName": tool, "toolSummary": "Save"},
    }


class Log:
    """The log of one conversation in the client's data folder `brain`. Each method adds one row and returns its place."""

    def __init__(self, brain: Path, conversation: str = ROOT, at: str = "") -> None:
        self.folder, self.conversation, self.at, self.step = brain / conversation, conversation, at, 0
        self.path = self.folder / ".system_generated" / "logs" / "transcript_full.jsonl"
        self.path.parent.mkdir(parents=True)

    def row(self, source: str, kind: str, status: str = "DONE", **fields: object) -> int:
        at = self.at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = {"step_index": self.step, "source": source, "type": kind, "status": status, "created_at": at, **fields}
        with open(self.path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")
        self.step += 1
        return self.step - 1

    # What a person writes, and what the client and the hooks add.

    def person(self, text: str, source: str = "USER_EXPLICIT") -> int:
        clock = "<ADDITIONAL_METADATA>\nThe current local time is: 2026-01-05T12:00:00+02:00.\n</ADDITIONAL_METADATA>"
        return self.row(source, "USER_INPUT", content=f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n{clock}")

    def system(self, text: str) -> int:
        return self.row("SYSTEM", "SYSTEM_MESSAGE", content=SYSTEM.format(text))

    def message(self, sender: str, text: str) -> int:
        return self.system(f"[Message] timestamp=2026-01-05T10:00:00Z sender={sender} priority=MESSAGE_PRIORITY_HIGH content={text}")

    def idle(self, helper: str, text: str) -> int:
        return self.message("system", f"Subagent {helper} has gone idle. This was the subagent's most recent response: {text}")

    def restarted(self) -> int:
        return self.message("system", RESTART)

    def shortened(self) -> int:
        return self.row("SYSTEM", "CHECKPOINT", input_tokens=990000, content="# Resuming from a compaction\n\nYou are continuing work.")

    # What the agent says and does. One row of calls is followed by one row for each, in the order of the calls.

    def agent(self, text: str = "", *calls: dict) -> int:
        fields = {name: value for name, value in (("content", text), ("tool_calls", [*calls])) if value}
        return self.row("MODEL", "PLANNER_RESPONSE", model="stand-in", **fields)

    def result(self, text: str, status: str = "DONE", **fields: object) -> int:
        times = "Created At: 2026-01-05T12:00:00+02:00\n" + "Completed At: 2026-01-05T12:00:00+02:00\n" * (status != "RUNNING")
        return self.row("MODEL", "GENERIC", status, content=times + text, **fields)

    def exited(self, code: int = 0, output: str = "ok") -> int:
        return self.result(f"Command exited with code {code}.\n\nCommand output:\n{output}\n", exit_code=code)

    def failed(self, status: str = "ERROR") -> int:
        return self.result("Encountered error in step execution: file does not exist", status, error="file does not exist")

    def running(self) -> int:
        """The command of this row went to the background. Its task has the number of the row."""
        return self.result(f"Tool is running as a background task with task id: {self.conversation}/task-{self.step}", "RUNNING")

    def ended(self, task: int, code: int = 0, output: str = "ok") -> int:
        name = f"{self.conversation}/task-{task}"
        return self.message(
            name,
            f'Task id "{name}" finished with result:\nDuration: 2s\nCommand exited with code {code}.\n\nCommand output:\n'
            f"{output}\r\n\nLog: file:///client/tasks/task-{task}.log",
        )

    def started(self, helper: str) -> int:
        made = {"conversationId": helper, "logAbsoluteUri": f"file:///client/{helper}/transcript.jsonl", "workspaceUris": []}
        return self.result(
            f"Created the following subagent:\n{json.dumps(made, indent=2)}\nThe subagent will send you a message when it "
            "has completed its task or requires guidance. There is no need to poll for its response."
        )

    # The payloads that the client sends for this conversation.

    def payload(self, event: str, last_input: str | None = "Compare the two lamps", *, root: str = "", **fields: object) -> dict:
        return {
            "hookEventName": event,
            "conversationId": self.conversation,
            "rootConversationId": root or self.conversation,
            "transcriptPath": str(self.path),
            "artifactDirectoryPath": str(self.folder),
            "cwd": str(self.folder.parent.parent / "work"),
            "workspacePaths": [str(self.folder.parent.parent / "work")],
            "modelName": "stand-in",
            "lastUserInput": last_input,
            **fields,
        }

    def stop(
        self, *, idle: bool = True, continuation: bool = False, last_input: str = "Compare the two lamps", reason: str = "NO_TOOL_CALL"
    ) -> dict:
        ends = {"terminationReason": reason, "fullyIdle": idle, "continuationActive": continuation}
        return self.payload("Stop", last_input, executionNum=0, **ends)

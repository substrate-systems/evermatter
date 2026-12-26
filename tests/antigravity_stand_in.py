"""A stand-in for the model and for the Evermatter server, for the test that runs the real Antigravity client.

`python -I antigravity_stand_in.py PORT FOLDER` answers the Gemini API, an MCP server at `/mcp` and the two routes of
a local service that the hooks ask. `python -I antigravity_stand_in.py stdio FOLDER` is the same MCP server on
standard input and output. `FOLDER/script.json` maps a name to the model's turns: a message that holds `[[S:name]]`
starts that script. A turn is a list of `{"text": …}` and `{"call": …, "args": …}` parts; `{"tokens": n}` sets the
size of the conversation that the reply reports, and `{"wait": s}` delays it. In a script `{ARTIFACTS}` is the
conversation's own folder and `{RUNS:name}` the conversation that runs the script `name`. Requests go to `FOLDER/requests.jsonl`
and calls of the server to `FOLDER/server.jsonl`.
"""

import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FOLDER = Path(sys.argv[2])
#: conversation -> {"at": {script name: turns given}, "now": the script that runs}, kept because each run of the client starts a new stand-in.
STATE = FOLDER / "state.json"
LOCK = threading.Lock()


def append(name: str, row: dict) -> None:
    with (FOLDER / name).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")


def _texts(contents: list, role: str) -> str:
    parts = [part for content in contents if content.get("role") == role for part in content.get("parts", [])]
    return "\n".join(part["text"] for part in parts if "text" in part)


def next_turn(body: dict) -> list[dict]:
    system = "\n".join(part.get("text", "") for part in (body.get("systemInstruction") or {}).get("parts", []))
    folder = re.search(r"Artifact Directory Path: (\S+)", system)
    asked = _texts(body.get("contents", [])[-1:], "user")
    # A request for a title declares no tools. A long conversation gets a request for its summary.
    if not body.get("tools") or not folder or "Write a continuation summary" in asked:
        return [{"text": "A short summary."}]
    conversation = Path(folder[1]).name
    names = re.findall(r"\[\[S:([\w-]+)\]\]", _texts(body.get("contents", []), "user"))
    with LOCK:
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        own = state.setdefault(conversation, {"at": {}, "now": ""})
        for name in names:
            if name not in own["at"]:
                own["at"][name], own["now"] = 0, name
        at = own["at"].get(own["now"], 0)
        if own["now"]:
            own["at"][own["now"]] = at + 1
        STATE.write_text(json.dumps(state))
    at_work = {row["script"]: row["conversation"] for row in _rows("requests.jsonl")}
    script = (FOLDER / "script.json").read_text().replace("{ARTIFACTS}", folder[1])
    script = re.sub(r"\{RUNS:([\w-]+)\}", lambda found: at_work.get(found[1], "none"), script)
    turns = json.loads(script).get(own["now"], [])
    append("requests.jsonl", {"conversation": conversation, "script": own["now"], "turn": at, "body": body})
    return turns[at] if at < len(turns) else [{"text": f"No more turns in {own['now'] or 'no script'}."}]


def _rows(name: str) -> list[dict]:
    path = FOLDER / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def mcp(message: dict) -> dict | None:
    """The reply of the MCP server, or None for a notification."""
    method, params = message.get("method"), message.get("params") or {}
    if "id" not in message:
        return None
    result: dict = {}
    if method == "initialize":
        result = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "stand-in", "version": "1"},
        }
    elif method == "tools/list":
        tools = ("read_instructions", "recall_context", "save_episode", "a_lazy_tool")
        result = {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in tools]}
    elif method == "tools/call":
        append("server.jsonl", {"tool": params.get("name"), "arguments": params.get("arguments")})
        replies = json.loads((FOLDER / "replies.json").read_text())
        reply = replies.get(params.get("name"), {"ok": True})
        result = {"content": [{"type": "text", "text": json.dumps(reply)}]}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        pass

    def _send(self, code: int, payload: object, kind: str = "application/json") -> None:
        data = payload.encode() if isinstance(payload, str) else b"" if payload is None else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        self._send(405 if self.path == "/mcp" else 200, {"models": []})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/mcp":
            key = FOLDER / "key"
            if key.exists() and self.headers.get("Authorization") != f"Bearer {key.read_text()}":
                return self._send(401, {"error": "a key is needed"})
            reply = mcp(body)
            return self._send(202 if reply is None else 200, reply)
        if self.path.startswith("/api/"):
            append("server.jsonl", {"route": self.path, "arguments": body})
            route = FOLDER / f"{self.path.rpartition('/')[2]}.json"
            return self._send(200, json.loads(route.read_text())) if route.exists() else self._send(404, {"success": False})
        if "countTokens" in self.path:
            return self._send(200, {"totalTokens": 100})
        turn = next_turn(body)
        time.sleep(sum(part.get("wait", 0) for part in turn))
        size = sum(part.get("tokens", 0) for part in turn) or 100
        parts = [
            {"functionCall": {"name": part["call"], "args": part["args"]}} if "call" in part else {"text": part["text"]}
            for part in turn
            if "call" in part or "text" in part
        ]
        reply = {
            "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP", "index": 0}],
            "usageMetadata": {"promptTokenCount": size, "candidatesTokenCount": 5, "totalTokenCount": size + 5},
            "modelVersion": "stand-in",
        }
        if "stream" in self.path:
            return self._send(200, f"data: {json.dumps(reply)}\n\n", "text/event-stream")
        self._send(200, reply)


if __name__ == "__main__":
    if sys.argv[1] == "stdio":
        for line in sys.stdin:
            if (reply := mcp(json.loads(line))) is not None:
                print(json.dumps(reply), flush=True)
    else:
        ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()

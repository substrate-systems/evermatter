"""A stand-in for the `media-text` resolver child that speaks its protocol and reaches no network.

The service starts the child through `media_text.child_command()`; `FakeChild` replaces that argv with a script that
reads the request from its input, records what it was started with, and writes the scenario's answer for the step.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from evermatter import media_text

SCRIPT = '''
import json, os, subprocess, sys, time
scenario = json.loads(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenario.json")).read())
request = json.loads(sys.stdin.read())
seen = {"argv": sys.argv[1:], "request": request, "environ": dict(os.environ), "cwd": os.getcwd()}
calls = os.path.join(os.getcwd(), "seen.jsonl")
with open(calls, "a") as handle:
    handle.write(json.dumps(seen) + "\\n")
# The scratch folder goes when a step ends, so a test that checks the starts after a save reads this log instead.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "starts.jsonl"), "a") as handle:
    handle.write(json.dumps(seen) + "\\n")
if scenario.get("sleep"):
    if scenario.get("grandchild"):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        open(os.path.join(os.getcwd(), "grandchild.pid"), "w").write(str(child.pid))
    time.sleep(scenario["sleep"])
answers = scenario.get("answers", {})
# A read of all comments starts the child once for each order, so a case may give "comments:top" and "comments:new".
answer = answers.get(request["step"] + ":" + str(request.get("comment_sort")), answers.get(request["step"]))
if answer is not None and not scenario.get("no_answer"):
    data = json.dumps(answer)
    if scenario.get("pad"):
        data += " " * scenario["pad"]
    open(sys.argv[1], "w").write(data)
sys.exit(scenario.get("exit", 0))
'''


class FakeChild:
    """The scenario file is read at each start, so a test changes the child's behaviour between two saves."""

    def __init__(self, directory: Path, monkeypatch) -> None:
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "fake_child.py").write_text(SCRIPT)
        monkeypatch.setattr(media_text, "child_command", lambda: [sys.executable, str(directory / "fake_child.py")])
        monkeypatch.setattr(media_text, "installed", lambda: True)
        self.behave()

    def behave(self, **scenario) -> None:
        (self.directory / "scenario.json").write_text(json.dumps(scenario))

    def all_starts(self) -> list[dict]:
        """Every start since the fake was made, oldest first, for a check made after the scratch folders are gone."""
        seen = self.directory / "starts.jsonl"
        return [json.loads(line) for line in seen.read_text().splitlines()] if seen.is_file() else []

    @staticmethod
    def starts(scratch: Path) -> list[dict]:
        """What each start of the child saw, oldest first."""
        seen = scratch / "seen.jsonl"
        return [json.loads(line) for line in seen.read_text().splitlines()] if seen.is_file() else []


def details(**changes) -> dict:
    """The child's `details` for a video the site describes, with `changes` applied."""
    return {
        "title": "A talk on tides", "uploader": "A Channel", "published": "2026-11-04", "description": "About tides.",
        "duration": 754, "availability": "public", "chapters": [{"start": 0, "title": "Start"}], "comment_count": 12,
        **changes,
    }


#: An automatic track as YouTube writes it: a style header that precedes the first cue, a line held across two cues,
#: and a short cue that repeats the line before it. Each sentence appears once in what the child writes.
SCROLLING_TRACK = (
    "WEBVTT\nKind: captions\nLanguage: en\nStyle:\n::cue(c.white) { color: rgb(255,255,255); }\n\n"
    "00:00:00.000 --> 00:00:07.000 align:start position:0%\nThe moon pulls the sea.\n\n"
    "00:00:07.000 --> 00:00:07.010 align:start position:0%\nThe moon pulls the sea.\n\n"
    "00:00:07.010 --> 00:00:12.000 align:start position:0%\nThe moon pulls the sea.\nSpring tides follow the new moon.\n\n"
    "00:00:12.000 --> 00:00:12.010 align:start position:0%\nSpring tides follow the new moon.\n"
)
KEPT_LINES = "[0:00] The moon pulls the sea.\n[0:07] Spring tides follow the new moon."


def _read_by_the_child(track: str) -> str | None:
    """The lines the child writes for `track`, read by the same code. A lean environment has no yt-dlp, so it gets the lines."""
    if importlib.util.find_spec("yt_dlp") is None:
        return KEPT_LINES
    from evermatter import link_resolver

    return link_resolver.transcript_from_bytes(track.encode(), max_chars=None)[0]


def captions(**changes) -> dict:
    """The child's `captions` for an uploader track in the video's language, with `changes` applied."""
    return {"kind": "uploader", "language": "en", "match": "video-language", "text": _read_by_the_child(SCROLLING_TRACK),
            **changes}


def text_answer(*, with_captions: bool = True, **detail_changes) -> dict:
    return {"ok": True, "step": "text", "details": details(**detail_changes),
            "captions": captions() if with_captions else None}


def comments_answer(count: int = 3, *, first: int = 0, availability: str | None = "public") -> dict:
    listed = [{"id": f"c{n}", "parent": "root", "text": f"comment {n}", "author": "A Reader", "like_count": n}
              for n in range(first, first + count)]
    return {"ok": True, "step": "comments", "comments": listed, "availability": availability}


def failure(cause: str) -> dict:
    return {"ok": False, "cause": cause, "message": "an invented message"}

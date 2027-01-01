"""Every module opens a media file to read through `media_open`. This reads the source alone, so it needs no codec."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "evermatter"


def _writes(call: ast.Call) -> bool:
    mode = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords if k.arg == "mode"), None)
    return isinstance(mode, ast.Constant) and mode.value == "w"


def _direct_opens(source: str) -> list[int]:
    """The lines that open a media file with PyAV or with faster-whisper's own decoder, however the name was imported."""
    tree = ast.parse(source)
    names = {"av": set(), "faster_whisper": set()}
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                package = name.name.split(".")[0]
                if name.name == "faster_whisper.audio":
                    found.add(node.lineno)
                elif name.name.startswith("av.container"):
                    found.add(node.lineno)
                elif package in names and (name.asname is None or name.name == package):
                    names[package].add(name.asname or package)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            package, imported = node.module.split(".")[0], {name.name for name in node.names}
            if (package == "av" and (imported & {"open", "container", "*"} or node.module.startswith("av.container"))
                    or node.module == "faster_whisper.audio"
                    or package == "faster_whisper" and imported & {"audio", "decode_audio"}):
                found.add(node.lineno)
    writing = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call) and _writes(node)}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and id(node) not in writing
                and (node.value.id in names["av"] and node.attr in ("open", "container")
                     or node.value.id in names["faster_whisper"] and node.attr in ("audio", "decode_audio"))):
            found.add(node.lineno)
    return sorted(found)


def test_no_module_opens_a_media_file_past_the_shared_reader():
    found = [f"{module.relative_to(PACKAGE)}:{line}" for module in sorted(PACKAGE.rglob("*.py"))
             if module != PACKAGE / "media_open.py" for line in _direct_opens(module.read_text(encoding="utf-8"))]
    assert found == []


@pytest.mark.parametrize("source", [
    "import av\nav.open(path)",
    "import av\nav.open(path, mode='r')",
    "import av as codecs\ncodecs.open(path)",
    "import av.error\nav.open(path)",
    "import av\nread = av.open",
    "from av import open",
    "from av import open as open_file",
    "from av.container import open",
    "import av\nav.container.open(path)",
    "import av.container as container\ncontainer.open(path)",
    "from av import container",
    "from av.container import core",
    "from av import *",
    "import faster_whisper\nfaster_whisper.decode_audio(path)",
    "import faster_whisper as whisper\nwhisper.audio.decode_audio(path)",
    "import faster_whisper.audio",
    "import faster_whisper.audio as audio",
    "from faster_whisper import audio",
    "from faster_whisper import decode_audio as decode",
    "from faster_whisper.audio import decode_audio",
])
def test_each_way_to_open_a_file_directly_is_found(source):
    assert _direct_opens(source)


@pytest.mark.parametrize("source", [
    "import av\nav.open(path, 'w', format='mp4')",
    "import av\nav.open(path, mode='w')",
    "import av\nav.AudioFifo()",
    "import wave\nwave.open(path)",
    "from faster_whisper import WhisperModel",
    "from faster_whisper.vad import VadOptions",
])
def test_a_written_file_and_other_names_are_left_alone(source):
    assert _direct_opens(source) == []

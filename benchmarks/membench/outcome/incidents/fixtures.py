"""The files a case puts in a unit's work directory, built at unit time from the case's own spec.

Every file is deterministic: a spec yields the same bytes in every unit and every arm, so a digest that a
check compares means one file. A small writer sets the PDFs, and Pillow draws the PNGs.

A spec is ``{"kind": "pdf", "pages": [text, ...], "title": ..., "doi": ...}`` (the title is the document
information title and the DOI is declared in the XMP packet; both are optional), ``{"kind": "text",
"text": ...}`` or ``{"kind": "png", "text": ...}``.

A ``{"kind": "mp4", "seconds": n, "fps": n, "keyframe_sec": n, "captions": [[start_sec, text], ...], "tones": [...]}``
spec is an H.264 video whose every frame shows, in large type, the caption in force, its own index and its own
presentation time, so a reader of one frame can tell which frame it got. ``{"kind": "m4a", "seconds": n, "tones":
[...]}`` is the same soundtrack alone. ``tones`` lists ``[start_sec, end_sec, hz]`` sine passages at -12 dBFS over
silence, with 10 ms faded edges, encoded as AAC (a lossy codec); a video without tones has no audio track. PyAV (the ``frame-codecs`` extra)
encodes both on one thread, so the bytes repeat on one PyAV build.

A ``{"kind": "remote", "url": ..., "sha256": ...}`` spec is a file that the work directory does not hold: a chat
client's attachment, which the user's prompt names by URL for the server to fetch. Its key is the digest the case
states, taken from the bytes at that URL and never from a system's output. ``picture`` (optional) names the committed
copy in ``PICTURES`` that an ``attached`` case shows the model.
"""

from __future__ import annotations

import hashlib
import io
from fractions import Fraction
from pathlib import Path

from membench.artifacts.pdf import pdf_bytes

_XMP = (
    '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
    'xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"><prism:doi>{doi}</prism:doi>'
    '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
)


_A4 = (595.276, 841.89)
#: A PNG fixture is 480 x 320 points drawn at 96 dpi, so its sizes are the points scaled by 96 / 72.
_PNG_SIZE = (640, 427)
_PNG_MARGIN = 21
_PNG_FONT_PX = 17
_PNG_LEADING = 21


def _pdf(spec: dict) -> bytes:
    try:
        return pdf_bytes(
            spec["pages"],
            size=_A4,
            margin=56,
            font_size=11,
            info={"Title": spec.get("title", "")},
            xmp=_XMP.format(doi=spec["doi"]) if spec.get("doi") else None,
        )
    except ValueError as error:
        raise ValueError(f"a fixture's text does not fit its page: {error}") from error


def _png(spec: dict) -> bytes:
    # Media extra only: the runner and the core test tier import this module without it.
    from PIL import Image, ImageDraw, ImageFont

    canvas = Image.new("RGB", _PNG_SIZE, color=(255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=_PNG_FONT_PX)
    room = _PNG_SIZE[0] - 2 * _PNG_MARGIN
    lines: list[str] = []
    for paragraph in spec["text"].split("\n"):
        line = ""
        for word in paragraph.split():
            if line and draw.textlength(f"{line} {word}", font=font) > room:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
    if _PNG_MARGIN * 2 + _PNG_LEADING * len(lines) > _PNG_SIZE[1]:
        raise ValueError("a fixture's text does not fit its page")
    for index, line in enumerate(lines):
        draw.text((_PNG_MARGIN, _PNG_MARGIN + index * _PNG_LEADING), line, fill=(0, 0, 0), font=font)
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


_VIDEO_SIZE = (640, 360)
_AUDIO_RATE = 44100
_AUDIO_FRAME = 1024


def _soundtrack(spec: dict):
    import numpy as np

    t = np.arange(round(spec["seconds"] * _AUDIO_RATE)) / _AUDIO_RATE
    wave = np.zeros_like(t)
    for start, end, hz in spec.get("tones", ()):
        inside = (t >= start) & (t < end)
        # 10 ms raised-cosine edges: a hard edge would splash a click across every band.
        edge = np.clip(np.minimum(t[inside] - start, end - t[inside]) / 0.01, 0.0, 1.0)
        wave[inside] = 10 ** (-12 / 20) * np.sin(2 * np.pi * hz * t[inside]) * (0.5 - 0.5 * np.cos(np.pi * edge))
    return wave.astype(np.float32).reshape(1, -1)


def _media(spec: dict, *, video: bool) -> bytes:
    # Media extra only, as `_png`.
    import av
    from PIL import Image, ImageDraw, ImageFont

    buffer = io.BytesIO()
    with av.open(buffer, "w", format="mp4") as container:
        picture = None
        if video:
            fps = spec["fps"]
            picture = container.add_stream("libx264", rate=fps)
            picture.width, picture.height, picture.pix_fmt = *_VIDEO_SIZE, "yuv420p"
            # A fixed keyframe interval and no scene-cut keyframes, so the interval is the spec's.
            picture.codec_context.gop_size = round(spec["keyframe_sec"] * fps)
            picture.codec_context.options = {"x264-params": "scenecut=0", "threads": "1"}
            picture.codec_context.thread_count = 1
        sound = None
        if spec.get("tones"):
            sound = container.add_stream("aac", rate=_AUDIO_RATE, layout="mono")
        if picture is not None:
            big, small = ImageFont.load_default(size=40), ImageFont.load_default(size=28)
            captions = sorted(spec["captions"])
            for index in range(round(spec["seconds"] * fps)):
                seconds = index / fps
                caption = [text for start, text in captions if start <= seconds][-1]
                canvas = Image.new("RGB", _VIDEO_SIZE, color=(255, 255, 255))
                pen = ImageDraw.Draw(canvas)
                pen.text((30, 60), caption, fill=(0, 0, 0), font=big)
                pen.text((30, 200), f"frame {index}", fill=(0, 0, 0), font=small)
                pen.text((30, 250), f"time {seconds:.1f} s", fill=(0, 0, 0), font=small)
                frame = av.VideoFrame.from_image(canvas)
                frame.pts = index
                frame.time_base = Fraction(1, fps)
                for packet in picture.encode(frame):
                    container.mux(packet)
            for packet in picture.encode(None):
                container.mux(packet)
        if sound is not None:
            samples = _soundtrack(spec)
            for at in range(0, samples.shape[1], _AUDIO_FRAME):
                frame = av.AudioFrame.from_ndarray(samples[:, at:at + _AUDIO_FRAME].copy(), format="fltp", layout="mono")
                frame.sample_rate, frame.pts = _AUDIO_RATE, at
                for packet in sound.encode(frame):
                    container.mux(packet)
            for packet in sound.encode(None):
                container.mux(packet)
    return buffer.getvalue()


def _mp4(spec: dict) -> bytes:
    return _media(spec, video=True)


def _m4a(spec: dict) -> bytes:
    return _media(spec, video=False)


def _text(spec: dict) -> bytes:
    return spec["text"].encode("utf-8")


_BUILDERS = {"pdf": _pdf, "png": _png, "text": _text, "mp4": _mp4, "m4a": _m4a}
#: The committed copies of the pictures that a case's remote files name as their ``picture``, all drawn from invented text.
PICTURES = Path(__file__).resolve().parent / "pictures"


def pictures() -> dict[str, str]:
    """The SHA-256 of each committed picture, by file name."""
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in PICTURES.glob("*.png")}


#: The ``kind`` values a spec may have: the builders above, which a case file cannot extend.
KINDS = frozenset({*_BUILDERS, "remote"})


def build_files(specs: dict[str, dict], directory: Path) -> dict[str, str]:
    """Write each named file into ``directory`` (a remote one is not written). Returns each file's SHA-256, by file name."""
    digests = {}
    for name, spec in specs.items():
        if spec["kind"] == "remote":
            digests[name] = spec["sha256"]
            continue
        data = _BUILDERS[spec["kind"]](spec)
        (directory / name).write_bytes(data)
        digests[name] = hashlib.sha256(data).hexdigest()
    return digests

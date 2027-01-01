"""Measure what the scene pictures of one video cost: seconds, peak memory, pictures and bytes.

    python scripts/measure_video_scene_pictures.py [VIDEO]

Each mode runs in a process of its own, so that one does not hide the memory of the other. No model runs. Without
a path the script makes a short test video of its own. Nothing is written outside a temporary folder.
"""

from __future__ import annotations

import json
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def make_video(path: Path, *, slides: int = 12, seconds: int = 10) -> None:
    import av
    import numpy as np

    with av.open(str(path), "w") as container:
        stream = container.add_stream("libx264", rate=5)
        stream.width, stream.height, stream.pix_fmt = 1920, 1080, "yuv420p"
        stream.options = {"g": "10", "preset": "ultrafast"}
        rng = np.random.default_rng(1)
        for _ in range(slides):
            blocks = rng.integers(0, 255, (9, 16, 3), dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(blocks.repeat(120, 0).repeat(120, 1), format="rgb24")
            for _ in range(5 * seconds):
                container.mux(stream.encode(frame))
        container.mux(stream.encode())


def measure(video: Path, scenes: bool) -> dict[str, object]:
    from evermatter import embeddings, scene_frames

    started, cpu = time.perf_counter(), time.process_time()
    if scenes:
        jpegs = [jpeg for _scene, jpeg in scene_frames.encode_jpegs(embeddings.sample_video_scenes(video)) if jpeg]
    else:
        embeddings._sample_video_keyframes(video)
        jpegs = []
    return {
        "scene pictures": "on" if scenes else "off", "seconds": round(time.perf_counter() - started, 2),
        "cpu_seconds": round(time.process_time() - cpu, 2), "pictures": len(jpegs), "bytes": sum(map(len, jpegs)),
        "peak_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
    }


def main(arguments: list[str]) -> None:
    if arguments[:1] == ["--one"]:
        print(json.dumps(measure(Path(arguments[2]), arguments[1] == "on")))
        return
    with tempfile.TemporaryDirectory() as scratch:
        video = Path(arguments[0]) if arguments else Path(scratch) / "slides.mp4"
        if not arguments:
            make_video(video)
        for state in ("off", "on"):
            subprocess.run([sys.executable, __file__, "--one", state, str(video)], check=True)


if __name__ == "__main__":
    main(sys.argv[1:])

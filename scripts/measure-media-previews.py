#!/usr/bin/env python3
"""Measure a synthetic preview workload on Linux with the media-cpu extra and FFmpeg."""

from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


def make_fixtures(root: Path) -> None:
    from PIL import Image, ImageDraw

    root.mkdir()
    with Image.effect_noise((4000, 3000), 16).convert("RGB") as photo:
        draw = ImageDraw.Draw(photo)
        for index in range(200):
            draw.rectangle((0, 0, 1000, 1000), fill=(index, 95, 180))
            photo.save(root / f"photo-{index}.jpg", quality=85)
    for index in range(10):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={20 + index}",
             "-t", "2", "-threads", "1", "-c:v", "libx264", str(root / f"video-{index}.mp4")],
            check=True,
        )
    with Image.new("RGB", (850, 1100), "white") as page:
        draw = ImageDraw.Draw(page)
        for index in range(20):
            draw.rectangle((100, 100, 750, 250), fill=(60, index * 10, 170))
            draw.text((110, 150), f"Synthetic report {index}", fill="white")
            page.save(root / f"report-{index}.pdf")


def save(vault: Path, source: Path, name: str | None = None):
    from evermatter import preserve
    from evermatter.governance.principal import library_scope

    with library_scope(), source.open("rb") as stream:
        return preserve.preserve_stream(
            vault, scope="Measurement", category="Fixtures", filename=name or source.name,
            stream=stream, text="Synthetic media preview measurement.",
        )


def cpu_seconds() -> float:
    return sum(usage.ru_utime + usage.ru_stime for usage in
               (resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)))


def seed_filings(vault: Path, files: list[Path]) -> list[tuple[Path, str]]:
    """Build the bound originals before timing the preview path."""
    from evermatter import media_previews
    from evermatter.kbdir import managed_root
    from evermatter.vault import render_frontmatter_document, serialize_frontmatter

    folder = managed_root(vault) / "Evidence" / "Measurement"
    folder.mkdir(parents=True, exist_ok=True)
    filings = []
    for source in files:
        binary = folder / source.name
        shutil.copyfile(source, binary)
        relative = binary.relative_to(vault).as_posix()
        with binary.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        fields = {
            "evidence_file": relative,
            "original_filename": source.name,
            "binary_sha256": digest,
            "binary_size": binary.stat().st_size,
        }
        page = render_frontmatter_document(serialize_frontmatter(fields), "Synthetic media fixture.\n")
        page = media_previews.stamp_intent(page, relative, digest)
        binary.with_name(binary.name + ".md").write_text(page, encoding="utf-8")
        filings.append((binary, digest))
    return filings


def measure(vault: Path, files: list[Path], enabled: bool) -> dict:
    from evermatter import media_jobs, media_previews, media_worker
    from evermatter.governance.principal import library_scope

    process = media_worker.MediaWorker(vault, execution_mode="process")
    ledger = media_jobs.MediaJobStore(vault)
    pdf = files[0].suffix == ".pdf"
    preview_bytes = 0
    filings = seed_filings(vault, files)
    start_cpu, start_wall = cpu_seconds(), time.perf_counter()
    for binary, digest in filings:
        assert media_previews.enqueue(vault, binary, expected_sha256=digest)
    completed = 0
    while claim := ledger.claim_next():
        assert claim.media_type == media_jobs.PREVIEW_MEDIA_TYPE
        process._process(claim)
        result = ledger.get(claim.id)
        assert result is not None and result.state == media_jobs.COMPLETED and result.last_error is None
        completed += 1
    assert completed == (len(files) if enabled and not pdf else 0)
    if pdf:
        with library_scope():
            for binary, _ in filings:
                _, jpeg = media_previews.show(vault, binary.relative_to(vault).as_posix())
                assert jpeg is not None
                preview_bytes += len(jpeg)
    else:
        for record in media_previews.store_path(vault).glob("*/*.json"):
            preview_bytes += record.stat().st_size
    wall = time.perf_counter() - start_wall
    cpu = cpu_seconds() - start_cpu
    peak = max(resource.getrusage(who).ru_maxrss for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    return {"files": len(files), "cpu_s": round(cpu, 3), "wall_s": round(wall, 3),
            "peak_process_rss_kib": peak, "preview_bytes": preview_bytes}


def foreground(vault: Path, source: Path) -> dict:
    from evermatter import media_jobs, media_previews, media_worker

    ledger = media_jobs.MediaJobStore(vault)
    process = media_worker.MediaWorker(vault, execution_mode="process")
    save(vault, source, "warm.jpg")
    first = ledger.claim_next()
    assert first is not None
    process._process(first)

    def timed_save(name: str) -> float:
        start = time.perf_counter()
        save(vault, source, name)
        return round((time.perf_counter() - start) * 1000, 3)

    idle = timed_save("idle.jpg")
    claim = ledger.claim_next()
    assert claim is not None
    decoding, release = threading.Event(), threading.Event()
    real_decode = media_previews._decode

    def hold_decode(*args, **kwargs):
        decoding.set()
        if not release.wait(10):
            raise TimeoutError("the foreground save did not return")
        return real_decode(*args, **kwargs)

    with patch.object(media_previews, "_decode", hold_decode), ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(process._process, claim)
        try:
            assert decoding.wait(10)
            busy = timed_save("busy.jpg")
            assert not future.done()
        finally:
            release.set()
        future.result()
    result = ledger.get(claim.id)
    assert result is not None and result.state == media_jobs.COMPLETED and result.last_error is None
    return {"idle_save_ms": idle, "save_ms_with_decoder_held": busy}


def run_case(root: Path, suffix: str, mode: str) -> dict:
    from _records_measurement_env import clear_inherited, isolate

    vault = root / "vault"
    clear_inherited()
    isolate(root, vault)

    from evermatter import media_engines
    from evermatter.init import init_vault

    os.environ.pop(media_engines.RUNTIME_DISABLE_ENV)
    enabled = mode == "on"
    os.environ[media_engines.ENGINES_ENV] = media_engines.PREVIEWS if enabled else ""
    init_vault(vault)
    files = sorted((root.parent / "fixtures").glob(f"*{suffix}"))
    if suffix == "foreground":
        return foreground(vault, next((root.parent / "fixtures").glob("*.jpg")))
    return measure(vault, files, enabled)


def main() -> None:
    if len(sys.argv) == 2:
        make_fixtures(Path(sys.argv[1]))
        return
    if len(sys.argv) > 2:
        root, suffix, mode = sys.argv[1:]
        print(json.dumps(run_case(Path(root), suffix, mode)))
        return
    with tempfile.TemporaryDirectory(prefix="measure-previews-", dir=Path.cwd()) as temp:
        root = Path(temp)
        # Run generation separately so its memory peak cannot carry into a measured subprocess.
        subprocess.run([sys.executable, __file__, str(root / "fixtures")], check=True)
        for suffix, kind in ((".jpg", "photo"), (".mp4", "video"), (".pdf", "PDF"), ("foreground", "foreground")):
            for mode in ("on",) if kind == "foreground" else ("off", "on"):
                case = root / f"{kind}-{mode}"
                command = [sys.executable, __file__, str(case), suffix, mode]
                print(kind, mode, subprocess.check_output(command, text=True).strip(), flush=True)


if __name__ == "__main__":
    main()

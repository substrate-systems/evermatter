#!/usr/bin/env python3
"""Measure the hosted ONNX picture-search pair on Linux, using cached artefacts.

Run with the project's ONNX and image-codec extras and set
EVERMATTER_MODEL_ARTIFACT_DIR to a cache containing the pinned image and image-query
artefacts. No model is downloaded during a run. Under an external cgroup v2 cap,
pass --memory-mib to verify the effective cap before running. For a fresh cgroup
peak and event counts per trial, invoke --stage and --repeats 1 in separate groups.

The serving process builds the real app without starting its transport or warm-up
tasks. Question time covers the text encoder. The paired run also times ranking.
The worker runs its durable queue and CLIP stage without the media supervisor,
OCR, faces or speech. The two queue sizes are one outstanding claim and a backlog
of 100. Still photos use one inference per claim in both cases.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

from evermatter.env_compat import SETTING_PREFIXES

MIB = 1024**2
PICTURES = 100
QUESTION = "Which picture shows a red circle?"
STAGES = {
    "server": ("server",),
    "query": ("query",),
    "single": ("single",),
    "backlog": ("backlog",),
    "both": ("query", "backlog"),
}


def resident(pid: int) -> dict[str, float]:
    """VmRSS includes shared resident pages. VmHWM preserves each process's peak."""
    fields = {"VmRSS": "rss_mib", "VmHWM": "hwm_mib", "RssAnon": "anon_mib"}
    try:
        lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    except (FileNotFoundError, ProcessLookupError):
        return {}
    result = {}
    for line in lines:
        key, _, value = line.partition(":")
        if key in fields:
            result[fields[key]] = int(value.split()[0]) / 1024
    return result


def group_dir() -> Path:
    relative = next(
        (
            line[3:]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        ),
        "",
    )
    return Path("/sys/fs/cgroup") / relative.lstrip("/")


def read_group_file(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return None


def create_pictures(root: Path):
    from PIL import Image, ImageDraw

    from evermatter.kbdir import kb_dirname
    from evermatter.media_jobs import MediaJob

    folder = root / kb_dirname() / "Sources"
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(PICTURES):
        path = folder / f"picture-{i:03}.png"
        size = (4096, 3072) if i % 10 == 0 else (640, 480)
        with Image.new("RGB", size, (i, 180, 240)) as image:
            draw = ImageDraw.Draw(image)
            draw.ellipse((i * 3, 10, i * 3 + 140, 150), fill=(240, i * 2, 20))
            image.save(path)
        sidecar = path.with_suffix(".png.md")
        sidecar.write_text("---\ntype: source\n---\n\n# Picture\n", encoding="utf-8")
        yield MediaJob(
            id=None,
            binary_path=path,
            sidecar_path=sidecar,
            media_type="image",
            do_ocr=False,
            do_clip=True,
        )


def wait_for(path: Path) -> None:
    while not path.exists():
        time.sleep(0.01)


def run_role(role: str, scratch: Path, paired: bool) -> None:
    root = scratch / "vault"
    from evermatter.runtime_resources import bootstrap

    started = time.perf_counter()
    bootstrap()
    if role in ("server", "query"):
        from evermatter.server import build_server

        app = build_server(require_auth=False)
    else:
        from evermatter.media_worker import MediaWorker

        worker = MediaWorker(root, execution_mode="process")
        store = worker._store
        assert store is not None
        jobs = list(create_pictures(root))
        if role == "backlog":
            for job in jobs:
                store.enqueue(job)
    from evermatter import embeddings

    pid = os.getpid()
    result = {"startup_s": time.perf_counter() - started, "rest": resident(pid)}
    (scratch / f"{role}.ready").touch()
    wait_for(scratch / "start")
    if role != "server":
        loader = embeddings.get_clip_query_model if role == "query" else embeddings.get_clip_model
        started = time.perf_counter()
        loader()
        result["load_s"] = time.perf_counter() - started
        result["loaded"] = resident(pid)
        if role == "query":
            started = time.perf_counter()
            vector = embeddings.embed_clip_text(QUESTION)
            result["question_s"] = time.perf_counter() - started
            result["vector_sha256"] = hashlib.sha256(vector.tobytes()).hexdigest()
        else:
            image_times = []
            for job in jobs:
                if role == "single":
                    store.enqueue(job)
                claim = store.claim_next()
                assert claim is not None
                started = time.perf_counter()
                worker._run_clip(claim)
                image_times.append(time.perf_counter() - started)
                store.complete(claim)
            index = embeddings.get_clip_index(root)
            if index.picture_count() != PICTURES:
                raise RuntimeError("The worker did not write all picture vectors")
            result["picture_s"] = image_times

    result["after"] = resident(pid)
    if paired and role == "query":
        wait_for(scratch / "backlog.json")
        index = embeddings.get_clip_index(root)
        started = time.perf_counter()
        result["ranking"] = [path for path, _, _ in index.search(vector, k=PICTURES)]
        result["rank_s"] = time.perf_counter() - started
    if role in ("single", "backlog"):
        paths, _, vectors = index.all_vectors()
        order = sorted(range(len(paths)), key=paths.__getitem__)
        result["vector_sha256"] = hashlib.sha256(vectors[order].tobytes()).hexdigest()
    if role != "server":
        result["released_model"] = embeddings.unload_clip_model()
        result["after_unload"] = resident(pid)
    result["peak"] = resident(pid)["hwm_mib"]
    if role in ("server", "query"):
        del app
    target = scratch / f"{role}.json"
    pending = target.with_suffix(".tmp")
    pending.write_text(json.dumps(result), encoding="utf-8")
    pending.rename(target)


def trial(stage: str) -> dict:
    roles = STAGES[stage]
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".bench-picture-search-", dir=Path.cwd()) as temp:
        scratch = Path(temp)
        schema = (
            Path(__file__).resolve().parents[1]
            / "tests"
            / "fixtures"
            / "Knowledge Base"
            / "_Schema"
        )
        shutil.copytree(schema, scratch / "vault" / "Knowledge Base" / "_Schema")
        (scratch / "home").mkdir()
        env = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(SETTING_PREFIXES)
        }
        env.update(
            HOME=str(scratch / "home"),
            XDG_STATE_HOME=str(scratch / "state"),
            XDG_CACHE_HOME=str(scratch / "home" / ".cache"),
            EVERMATTER_VAULT_PATH=str(scratch / "vault"),
            EVERMATTER_STATE_ROOT=str(scratch / "state"),
            EVERMATTER_WRITER_LEASE_STATE_DIR=str(scratch / "state" / "writer-lease"),
            EVERMATTER_MODEL_ARTIFACT_DIR=os.environ["EVERMATTER_MODEL_ARTIFACT_DIR"],
            EVERMATTER_ONNX_SHARE_WEIGHTS=os.environ.get("EVERMATTER_ONNX_SHARE_WEIGHTS", "1"),
            EVERMATTER_EMBED_BACKEND="onnx",
            EVERMATTER_DISABLE_EMBEDDINGS="1",
            EVERMATTER_DISABLE_MEDIA_EXTRACTION="1",
            EVERMATTER_DISABLE_QUERY_LOG="1",
            HF_HUB_OFFLINE="1",
        )
        if threads := os.environ.get("EVERMATTER_CPU_THREADS"):
            env["EVERMATTER_CPU_THREADS"] = threads
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import os; from pathlib import Path; from evermatter import state_migration as m; "
                "authority = m.assert_offline_migration_authority(source='measurement fixture'); "
                "m.migrate_vault_state_offline(Path(os.environ['EVERMATTER_VAULT_PATH']), authority=authority)",
            ],
            cwd=scratch,
            env=env,
            check=True,
        )
        children = {}
        peak = 0.0
        try:
            for role in roles:
                child_env = dict(env)
                if role == "server":
                    child_env["EVERMATTER_DISABLE_CLIP"] = "1"
                children[role] = subprocess.Popen(
                    [
                        sys.executable,
                        __file__,
                        "--role",
                        role,
                        str(scratch),
                        str(int(len(roles) == 2)),
                    ],
                    cwd=scratch,
                    env=child_env,
                )
            released = False
            while any(child.poll() is None for child in children.values()):
                if not released and all((scratch / f"{role}.ready").exists() for role in roles):
                    (scratch / "start").touch()
                    released = True
                peak = max(
                    peak, sum(resident(child.pid).get("rss_mib", 0) for child in children.values())
                )
                if any(child.poll() not in (0, None) for child in children.values()):
                    break
                if time.monotonic() - started > 600:
                    raise TimeoutError(f"{stage} did not complete in 600 seconds")
                time.sleep(0.02)
        finally:
            exit_codes = {}
            for role, child in children.items():
                code = child.poll()
                if code is None:
                    child.terminate()
                    child.wait()
                exit_codes[role] = code
        results = {}
        for role in roles:
            result = scratch / f"{role}.json"
            if result.exists():
                results[role] = json.loads(result.read_text(encoding="utf-8"))
        return {
            "stage": stage,
            "exit_codes": exit_codes,
            "sampled_sum_rss_mib": peak,
            "wall_s": time.monotonic() - started,
            "roles": results,
        }


def spread(values: list[float]) -> list[float]:
    return [round(value, 4) for value in (min(values), statistics.median(values), max(values))]


def summary(stage: str, rows: list[dict]) -> dict:
    result = {"sampled_sum_rss_mib": spread([row["sampled_sum_rss_mib"] for row in rows])}
    for role in STAGES[stage]:
        samples = [row["roles"][role] for row in rows if role in row["roles"]]
        if not samples:
            continue
        result[role] = {
            field: spread([sample[field] for sample in samples])
            for field in ("startup_s", "load_s", "question_s", "rank_s", "peak")
            if field in samples[0]
        }
        for field in ("rest", "loaded", "after", "after_unload"):
            if field in samples[0]:
                result[role][field] = {
                    metric: spread([sample[field][metric] for sample in samples])
                    for metric in ("rss_mib", "anon_mib")
                }
        if "picture_s" in samples[0]:
            result[role]["picture_s"] = spread(
                [t for sample in samples for t in sample["picture_s"]]
            )
    return result


def main() -> int:
    if sys.argv[1:2] == ["--role"]:
        role, directory, paired = sys.argv[2:]
        run_role(role, Path(directory), bool(int(paired)))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--memory-mib", type=int, help="verify this external cgroup v2 hard cap")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    cache = os.environ.get("EVERMATTER_MODEL_ARTIFACT_DIR")
    if not cache or not Path(cache).is_absolute():
        parser.error("set EVERMATTER_MODEL_ARTIFACT_DIR to an absolute cache path")
    group = group_dir()
    limit = read_group_file(group / "memory.max")
    if args.memory_mib is not None and limit != str(args.memory_mib * MIB):
        parser.error(f"memory.max is {limit}, expected {args.memory_mib * MIB} bytes")
    failed = False
    print(
        json.dumps(
            {
                "memory_max": limit,
                "onnxruntime": version("onnxruntime"),
                "spread": ["min", "median", "max"],
            }
        ),
        flush=True,
    )
    for stage in (args.stage,) if args.stage else STAGES:
        rows = []
        for _ in range(args.repeats):
            before = read_group_file(group / "memory.events")
            row = trial(stage)
            failed |= any(code != 0 for code in row["exit_codes"].values())
            if args.memory_mib is not None and (peak := read_group_file(group / "memory.peak")):
                row["cgroup_peak_bytes"] = int(peak)
            row["memory_events_before"] = before
            row["memory_events_after"] = read_group_file(group / "memory.events")
            print(json.dumps(row), flush=True)
            rows.append(row)
        print(json.dumps({"stage": stage, "spread": summary(stage, rows)}), flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

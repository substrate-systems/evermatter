"""The encoder of a measurement: a small one that is built here, or the product's own from a folder.

The small one is the tests' (`native/test_vector_search_parity.py`), widened to 1,024, so its vectors have the size of
the served model's. It is built once, in a process of its own, because only that process may import `onnx`. A measured
process finds it through a module in the site-packages of its release (`install`). That module waits: it changes
`embedding_backend` and `recall_space` when the program itself imports them, and imports nothing before.

`python -m user_cost.encoder cost` says what a served model costs more than the small one, by role.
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
import tomllib
from pathlib import Path
from typing import Any

from .box import REPOSITORY, WORK

WIDTH = 1024
MARK = "user-cost-encoder.json"
SMALL = "tiny-1024"
MODULE = "user_cost_encoder"
#: What a page or a row of the vaults here is written with. The tokenizer reads any other word by its letters.
WORDS = tuple(dict.fromkeys(
    "note about topic insight prose paragraph so the is realistically sized and body text gives something to rank on "
    "see ref for context inline related observations records keeps gate shut at night reading report raw notes from "
    "field kelp harbor tide stone wall survey census anchor winter rope lantern pilot chisel plane mallet fern moss "
    "orchid novel atlas library bridge valley meadow shelf bench oak willow island north south east west".split()))

#: The module in a release. It uses no import but `sys` and the two built-in modules that cost nothing, because the
#: launcher and the door, which hold no encoder, load it too.
_SOURCE = '''"""Placed here by a measurement of memory. It waits until the program imports the module that it changes."""
import sys, _signal, _thread

MODEL, FOLDER = {model!r}, {folder!r}


def backend(module):
    module._SERVED[MODEL] = module.ServedArtifact(
        revision="0" * 40, source=(), quantization=module.ORT_DYNAMIC_INT8, file_format=module.ONNX_EXTERNAL_DATA,
        allow_local_build=True)
    module._DECLARED[MODEL] = ("", "", "cls", "<pad>")
    module._COLLAPSES_WHITESPACE = module._COLLAPSES_WHITESPACE | {{MODEL}}
    import os.path

    def resolve(model, filename, revision=None):
        path = os.path.join(FOLDER, filename)
        if not os.path.isfile(path):
            raise FileNotFoundError(filename)
        return path

    module._resolve = resolve


def space(module):
    module.DECLARED_DIMS[MODEL] = {width}


CHANGES = {{"evermatter.embedding_backend": backend, "evermatter.recall_space": space}} if FOLDER else {{}}


class Finder:
    @staticmethod
    def find_spec(name, path=None, target=None):
        change = CHANGES.get(name)
        if change is None:
            return None
        for other in sys.meta_path:
            if other is not Finder and (spec := other.find_spec(name, path, target)) is not None:
                run = spec.loader.exec_module

                def exec_module(module):
                    run(module)
                    change(module)

                spec.loader.exec_module = exec_module
                return spec
        return None


def report(name):
    embeddings = sys.modules.get("evermatter.embeddings")
    import json, os

    said = None if embeddings is None else embeddings.index_cache_status()
    with open(name + ".part", "w") as file:
        json.dump({{"vectors": said, "onnx": "onnx" in sys.modules, "tracemalloc": "tracemalloc" in sys.modules
                   and sys.modules["tracemalloc"].is_tracing()}}, file)
    os.replace(name + ".part", name)


def asked(number, frame):
    # On a thread of its own: the main thread may hold the lock that the answer needs.
    import os

    _thread.start_new_thread(report, (f"{{__file__}}.{{os.getpid()}}",))


sys.meta_path.insert(0, Finder)
_signal.signal(_signal.SIGUSR2, asked)
'''


def tokenizer(words: tuple[str, ...] = WORDS) -> dict[str, Any]:
    """The tests' tokenizer, in the shape of the served model's file, over the words of the vaults here."""
    import base64

    special = ["<s>", "<pad>", "</s>", "<unk>"]
    part = {name: {"SpecialToken": {"id": name, "type_id": 0}} for name in special}
    single = [part["<s>"], {"Sequence": {"id": "A", "type_id": 0}}, part["</s>"]]
    known = [*words, *map(str, range(100))]
    letters = "\u2581abcdefghijklmnopqrstuvwxyz0123456789"
    pieces = [(f"\u2581{word}", -2.0) for word in known] + [(piece, -6.0) for piece in letters]
    charsmap = (1024).to_bytes(4, "little") + bytes(1024)  # a character map without a rule
    return {
        "version": "1.0", "truncation": None, "padding": None, "decoder": None,
        "added_tokens": [
            {"id": at, "content": name, "single_word": False, "lstrip": False, "rstrip": False, "normalized": False,
             "special": True} for at, name in enumerate(special)],
        "normalizer": {"type": "Sequence", "normalizers": [
            {"type": "Precompiled", "precompiled_charsmap": base64.b64encode(charsmap).decode()},
            {"type": "Replace", "pattern": {"Regex": " {2,}"}, "content": " "}]},
        "pre_tokenizer": {"type": "Metaspace", "replacement": "\u2581", "prepend_scheme": "always", "split": True},
        "post_processor": {
            "type": "TemplateProcessing", "single": single, "pair": [*single, {"Sequence": {"id": "B", "type_id": 1}}],
            "special_tokens": {
                name: {"id": name, "ids": [special.index(name)], "tokens": [name]} for name in ("<s>", "</s>")}},
        "model": {"type": "Unigram", "unk_id": 3, "byte_fallback": False,
                  "vocab": [*((name, 0.0) for name in special), *pieces]},
    }


def model_name(table: int) -> str:
    return f"user-cost/{SMALL}" if table == WIDTH else f"user-cost/{SMALL}-table-{table}"


def _build(folder: Path, table: int) -> None:
    """Write the model. Only the process that `build` starts comes here: it holds `onnx`."""
    import types

    import numpy as np
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    from evermatter import embedding_backend

    name = model_name(table)
    os.environ[embedding_backend.ARTIFACT_DIR_ENV] = str(folder / "artifacts")
    module = types.ModuleType(MODULE)
    exec(compile(_SOURCE.format(model=name, folder=str(folder), width=WIDTH), MODULE, "exec"), module.__dict__)  # noqa: S102
    module.backend(embedding_backend)
    spec, rng = tokenizer(), np.random.default_rng(7)
    rows = rng.standard_normal((len(spec["model"]["vocab"]), table)).astype(np.float32)
    rows[:3] *= 0.1
    graph = helper.make_graph(
        [helper.make_node("Gather", ["table", "input_ids"], ["embedded"]),
         helper.make_node("ReduceMean", ["embedded"], ["mean"], axes=[1], keepdims=1),
         helper.make_node("Add", ["embedded", "mean"], ["mixed"]),
         helper.make_node("Tanh", ["mixed"], ["activated"]),
         helper.make_node("MatMul", ["activated", "weight"], ["token_embeddings"])],
        "tiny",
        [helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["batch", "sequence"])],
        [helper.make_tensor_value_info("token_embeddings", TensorProto.FLOAT, ["batch", "sequence", WIDTH])],
        [numpy_helper.from_array(rows, "table"),
         numpy_helper.from_array(rng.standard_normal((table, WIDTH)).astype(np.float32), "weight")])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 8
    served = embedding_backend._SERVED[name]
    artifact = embedding_backend.artifact_dir(name, served)
    artifact.mkdir(parents=True)
    graph_file, weights = served.files
    onnx.save_model(model, str(artifact / graph_file), save_as_external_data=True, all_tensors_to_one_file=True,
                    location=weights, size_threshold=0)
    manifest = {**embedding_backend._artifact_identity(name, served),
                "digest": embedding_backend._artifact_digest(artifact, served.files)}
    (artifact / embedding_backend._ARTIFACT_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "tokenizer.json").write_text(json.dumps(spec), encoding="utf-8")
    (folder / MARK).write_text(json.dumps({"model": name, "width": WIDTH, "table": table}), encoding="utf-8")


def _onnx_packages() -> Path:
    """A folder with `onnx` and what it needs, at the versions of `uv.lock`, outside the environment of the arms."""
    locked = {found["name"]: found for found in tomllib.loads((REPOSITORY / "uv.lock").read_text())["package"]}
    wanted, names = [], ["onnx"]
    while names:
        name = names.pop()
        if name != "numpy" and f"{name}=={locked[name]['version']}" not in wanted:  # numpy is in the environment
            wanted.append(f"{name}=={locked[name]['version']}")
            names += [need["name"] for need in locked[name].get("dependencies", ())]
    folder = WORK / f"onnx-{locked['onnx']['version']}"
    if not (folder / "onnx").is_dir():
        subprocess.run(["uv", "pip", "install", "--quiet", "--python", sys.executable, "--no-deps", "--target", folder,
                        *wanted], check=True)
    return folder


def build(folder: Path, table: int = WIDTH) -> Path:
    """The small model in ``folder``, built once. ``table`` widens its inner table, and with it its memory, but not its
    vectors."""
    if (folder / MARK).is_file():
        return folder
    folder.mkdir(parents=True)
    path = os.pathsep.join([str(REPOSITORY / "src"), str(REPOSITORY / "benchmarks"), str(_onnx_packages())])
    subprocess.run([sys.executable, "-m", "user_cost.encoder", "build", "--here", "--out", folder, "--table", str(table)],
                   env={**os.environ, "PYTHONPATH": path}, check=True)
    return folder


def small() -> Path:
    return build(WORK / "encoder" / SMALL)


def _mark(model: Path) -> dict[str, Any] | None:
    mark = model / MARK
    return json.loads(mark.read_text(encoding="utf-8")) if mark.is_file() else None


def label(model: Path) -> str:
    """How the files of a run name this encoder."""
    mark = _mark(model)
    return "served" if mark is None else mark["model"].partition("/")[2]


def install(site_packages: Path, model: Path) -> None:
    """Let every process of a release find the encoder in ``model``, without a line of test code in the product."""
    mark = _mark(model)
    text = _SOURCE.format(model=mark and mark["model"], folder=mark and str(model.resolve()), width=WIDTH)
    (site_packages / f"{MODULE}.py").write_text(text, encoding="utf-8")
    (site_packages / f"{MODULE}.pth").write_text(f"import {MODULE}\n", encoding="utf-8")


def settings(model: Path) -> dict[str, str]:
    """The product's own settings that name the encoder. A served one lies in ``model`` as in a hub cache (`HF_HOME`):
    `hub/` with the snapshot, and `exomem-artifacts/` with the built files."""
    mark = _mark(model)
    offline = {"EVERMATTER_EMBED_BACKEND": "onnx", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    if mark is None:
        from evermatter import recall_space

        return {**offline, "HF_HOME": str(model.resolve()), "EVERMATTER_RECALL_MODEL": recall_space.PERSONAL_MODEL}
    return {**offline, "EVERMATTER_RECALL_MODEL": mark["model"],
            "EVERMATTER_MODEL_ARTIFACT_DIR": str(model.resolve() / "artifacts")}


def sha256(model: Path) -> str:
    """Of every file of the encoder, with its name."""
    whole = hashlib.sha256()
    for file in sorted(path for path in model.rglob("*") if path.is_file()):
        whole.update(str(file.relative_to(model)).encode() + b"\0")
        with file.open("rb") as content:
            while part := content.read(8 << 20):
                whole.update(part)
    return whole.hexdigest()


def cost(served: Path, engine: Path, repeats: int, *, tiny: Path | None = None, notes: int = 60) -> dict[str, Any]:
    """What ``served`` costs more than the small encoder: private bytes of the worker, and of the engine in `mix`.

    Each model needs vaults of its own, because a store holds the vectors of one model.
    """
    import tempfile

    from . import arms, sampler, stores

    found: dict[str, dict[str, Any]] = {role: {"tiny": [], "served": []} for role in ("worker", "engine")}
    work = Path(tempfile.mkdtemp(prefix="encoder-cost-", dir=WORK))
    for name, model in (("tiny", tiny or small()), ("served", served)):
        stores.build(work / name, notes=notes, seed=7, model=model, modes=("store",))
        words = json.loads((work / name / "store/store.json").read_text())["words"]
        for _ in range(repeats):
            for arm_name, role in (("worker", "worker"), ("mix", "engine")):
                root = stores.lay_out(work / name, "store", f"encoder-{os.getpid()}")
                arm = arms.make(arm_name, root, engine=engine if arm_name == "mix" else None, model=model)
                arm.start(stores.Outside())
                try:
                    for word in words[:8]:
                        arms.answered(arm, {"tool": "search_memory", "arguments": {"query": word}})
                    held = sampler.process(arm.processes()[role], role)
                    found[role][name].append(held["private"])
                finally:
                    arm.stop()
    shutil.rmtree(work)
    for held in found.values():
        held["more"] = int(statistics.median(held["served"]) - statistics.median(held["tiny"]))
    return {**found, "encoder_sha256": sha256(served)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m user_cost.encoder")
    commands = parser.add_subparsers(dest="command", required=True)
    making = commands.add_parser("build", help="build the small encoder into a folder")
    making.add_argument("--out", type=Path, required=True)
    making.add_argument("--table", type=int, default=WIDTH, help="the width of its inner table")
    making.add_argument("--here", action="store_true", help=argparse.SUPPRESS)  # in a process that has `onnx`
    costing = commands.add_parser("cost", help="what a served model costs more than the small one")
    costing.add_argument("--served", type=Path, required=True, help="a folder like HF_HOME, or one that `build` made")
    costing.add_argument("--out", type=Path, required=True)
    costing.add_argument("--repeats", type=int, default=3)
    costing.add_argument("--engine", type=Path, default=os.environ.get("EVERMATTER_READ_ENGINE_BINARY"))
    given = parser.parse_args(argv)
    if given.command == "build":
        (_build if given.here else build)(given.out, given.table)
        return 0
    if given.engine is None:
        parser.error("--engine names the read engine's program, or EVERMATTER_READ_ENGINE_BINARY does")
    given.out.write_text(json.dumps(cost(given.served, given.engine, given.repeats), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

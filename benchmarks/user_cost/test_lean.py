from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from user_cost import lean

ROOT = Path(__file__).resolve().parents[2]
#: The arm's own settings under the lean ones, as far as these readings depend on them.
BASE = {
    "cell-lean": {"EVERMATTER_CLOUD_CELL": "1", "EVERMATTER_CLOUD_RESOURCE_POLICY": "service-v1",
                  "EVERMATTER_PASSAGE_MATRIX_BYTES": str(512 * lean.MIB)},
    "worker-lean": {"EVERMATTER_PASSAGE_MATRIX_BYTES": "1"},
}
#: Each setting through the code that uses it.
READ_BACK = """
import json
from evermatter import cloud_cell, embedding_backend, find_corpus, passage_matrix, runtime_resources

class Options:
    def add_session_config_entry(self, *entry): pass

policy = runtime_resources.resolve_policy()
options = Options()
runtime_resources.configure_onnx_session_options(options, default_threads=embedding_backend.SERVED_DEFAULT_THREADS)
print(json.dumps({
    "profile": cloud_cell.resource_policy(),
    "EVERMATTER_PASSAGE_MATRIX_BYTES": passage_matrix.ceiling(),
    "EVERMATTER_PAGE_CACHE_BYTES": find_corpus._page_cache_bytes(),
    "EVERMATTER_SYNC_WORKERS": policy.sync_workers,
    "EVERMATTER_CPU_THREADS": options.intra_op_num_threads,
    "EVERMATTER_EMBED_BATCH": embedding_backend.batch_size_for("cpu"),
}))
"""


def _read_back(settings: dict[str, str]) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if not key.startswith(("EVERMATTER_", "EXOMEM_", "KB_MCP_"))}
    return subprocess.run([sys.executable, "-c", READ_BACK], env={**env, "PYTHONPATH": str(ROOT / "src"), **settings},
                          cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)


@pytest.mark.parametrize("arm", lean.ARMS)
def test_every_setting_reaches_the_code_that_uses_it(arm):
    plain, lowered = (json.loads(_read_back({**BASE[arm], **extra}).stdout) for extra in ({}, lean.settings(arm)))
    assert plain.pop("profile") == lowered.pop("profile") == ("service-v1" if arm == "cell-lean" else "legacy")
    assert set(lowered) == set(lean.settings(arm)) and lowered
    assert {name: str(value) for name, value in lowered.items()} == lean.settings(arm)
    # None is a cache without a bound. The encoder of a cell has one thread already.
    same = {name for name in plain if plain[name] == lowered[name]}
    assert same == ({"EVERMATTER_CPU_THREADS"} if arm == "cell-lean" else set())
    assert all(plain[name] is None or plain[name] > lowered[name] for name in set(plain) - same)


@pytest.mark.parametrize("arm", lean.ARMS)
@pytest.mark.parametrize("name", ["EVERMATTER_SYNC_WORKERS", "EVERMATTER_CPU_THREADS"])
def test_the_threads_are_the_fewest_that_the_code_allows(arm, name):
    fewer = str(int(lean.settings(arm)[name]) - 1)
    refused = _read_back({**BASE[arm], **lean.settings(arm), name: fewer})
    assert refused.returncode != 0 and name in refused.stderr


def test_every_setting_named_exists_in_the_product():
    code = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "src" / "evermatter").rglob("*.py"))
    names = {row.name for row in lean.TAKEN} | set(lean.LEFT)
    assert not {row.name for row in lean.TAKEN} & set(lean.LEFT)
    assert {name for name in names if name.startswith("EVERMATTER_") and name not in code} == set()


def test_only_the_two_lean_arms_have_settings():
    for arm in ("cell", "worker", "mix"):
        with pytest.raises(ValueError):
            lean.settings(arm)


def test_the_list_of_imports_charges_each_group_with_its_own_memory(tmp_path, monkeypatch):
    (tmp_path / "shed.py").write_text("import rake\ntry:\n    import twine\nexcept ImportError:\n    twine = None\n")
    (tmp_path / "rake.py").write_text("handle = b'r' * (24 << 20)\n")
    (tmp_path / "twine.py").write_text("ball = b't' * (12 << 20)\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    found = lean.imports(("shed", "no_such_module"), repeats=1)
    rows = {row["group"]: row for row in found["groups"]}
    assert list(rows) == ["rake", "twine"]
    assert 24 <= rows["rake"]["private"] / lean.MIB < 26 and 12 <= rows["twine"]["private"] / lean.MIB < 14
    assert rows["rake"]["brought_by"] == rows["twine"]["brought_by"] == "shed"
    assert not rows["rake"]["starts_without"] and rows["twine"]["starts_without"]
    assert rows["rake"]["needed"] is None
    assert list(found["missing"]) == ["no_such_module"]
    assert found["whole"] >= found["interpreter"] + 36 * lean.MIB

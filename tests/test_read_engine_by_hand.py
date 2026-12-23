"""The steps of docs/release.md put the read engine beside a release, where the service runs it and imports nothing."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import site
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from evermatter import __version__, read_engine_client

ROOT = Path(__file__).resolve().parents[1]

pytestmark = [
    pytest.mark.reads_repository_docs,
    pytest.mark.skipif(sys.platform != "linux", reason="the read engine has Linux wheels only"),
]


def _wheel(directory: Path) -> Path:
    """An engine wheel that also holds what no engine wheel may bring into the service: a module and a `.pth` line."""
    info = f"evermatter_core-{__version__}.dist-info"
    files = {
        f"evermatter_core-{__version__}.data/scripts/{read_engine_client.BINARY_NAME}": "#!/bin/sh\nexit 0\n",
        "engine_stray.py": "",
        "engine_stray.pth": "import sys; sys.engine_stray = True\n",
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: evermatter-core\nVersion: {__version__}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = "".join(
        f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b'=').decode()},{len(text)}\n"
        for path, text in files.items()
    )
    directory.mkdir()
    wheel = directory / f"evermatter_core-{__version__}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, text in {**files, f"{info}/RECORD": f"{record}{info}/RECORD,,\n"}.items():
            archive.writestr(path, text)
    return wheel


@pytest.fixture
def release(tmp_path: Path) -> Path:
    """The interpreter of a release's environment, which finds this checkout's package in isolated mode."""
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "release")], check=True)
    [packages] = (tmp_path / "release" / "lib").glob("python*/site-packages")
    (packages / "here.pth").write_text("\n".join([str(ROOT / "src"), *site.getsitepackages()]) + "\n", encoding="utf-8")
    return tmp_path / "release" / "bin" / "python"


def _answer(python: Path, code: str) -> str:
    return subprocess.run([str(python), "-I", "-c", code], check=True, capture_output=True, text=True).stdout.strip()


def test_the_steps_by_hand_give_the_release_its_engine_and_the_service_no_module_of_it(tmp_path: Path, release: Path) -> None:
    text = (ROOT / "docs/release.md").read_text(encoding="utf-8")
    section = text.split("#### Add the read engine to a service by hand", 1)[1].split("\n### ", 1)[0]
    lines = [line.strip() for block in re.findall(r"```bash\n(.*?)```", section, re.DOTALL) for line in block.splitlines()]
    steps = [line for line in lines if line.startswith(("folder=", "uv pip install"))]
    assert len(steps) == 2, "the guide names the folder and the install command once each"
    state = "from evermatter import read_engine_client as c; print(c.availability(environ={}).reason)"
    assert _answer(release, state) == "not_installed"
    wheel = _wheel(tmp_path / "wheels")
    before = sorted(release.parent.parent.glob("lib/python*/site-packages/*"))
    env = {name: value for name, value in os.environ.items() if not name.startswith(("UV_", "PIP_", "PYTHON"))}

    subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + "\n".join(steps)], check=True, capture_output=True, text=True,
        env={**env, "UV_NO_CONFIG": "1", "UV_CACHE_DIR": str(tmp_path / "cache"), "python": str(release), "wheels": str(wheel.parent)},
    )

    engine = read_engine_client.engine_binary(release)
    assert engine.is_file() and os.access(engine, os.X_OK)
    # Found, and still off: only the switch starts it.
    assert _answer(release, state) == "switch"
    assert sorted(release.parent.parent.glob("lib/python*/site-packages/*")) == before
    stray = "import importlib.util as u, sys; print(u.find_spec('engine_stray'), hasattr(sys, 'engine_stray'))"
    assert _answer(release, stray) == "None False"

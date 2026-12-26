"""Install a published release for the night, and check it again before the start. Nothing is built.

    python3 -I prepare.py install VERSION     the two wheels from PyPI, each compared with PyPI's own hash
    python3 -I prepare.py install-proof VERSION WHEEL_DIRECTORY    local release wheels, for the runner proof
    python3 -I prepare.py verify VERSION      the installed files against release-VERSION.json

``install`` takes ``evermatter-VERSION-py3-none-any.whl`` for Python and lets that release's own installer fetch the engine
(``evermatter_core-VERSION-…x86_64.whl``), which checks the publisher of the wheel. The engine must then be, byte for byte,
the program inside the wheel that PyPI names.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
UV = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
ENVIRONMENT = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home()), "LANG": "C.UTF-8",
    "UV_PYTHON_DOWNLOADS": "never", "UV_NO_CONFIG": "1", "EVERMATTER_UV": UV,
}


def sha(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stop(why: str) -> None:
    raise SystemExit(f"NOT READY: {why}")


def published(name: str, version: str, end: str) -> tuple[str, str, str]:
    """The file of this release on PyPI whose name ends so, its address and its hash."""
    try:
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as reply:
            files = json.load(reply)["urls"]
    except urllib.error.HTTPError as error:
        stop(f"PyPI has no {name} {version} ({error.code})")
    except OSError as error:
        stop(f"PyPI does not answer: {error}")
    found = [file for file in files if file["filename"].endswith(end) and not file.get("yanked")]
    if len(found) != 1:
        stop(f"PyPI has {len(found)} files {name} {version} that end with {end}")
    return found[0]["filename"], found[0]["url"], found[0]["digests"]["sha256"]


def fetched(folder: Path, name: str, url: str, expected: str) -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = folder / name
    if not file.exists() or sha(file) != expected:
        with urllib.request.urlopen(url, timeout=120) as reply:
            file.write_bytes(reply.read())
    if sha(file) != expected:
        stop(f"{name} has another hash than PyPI says")
    return file


def paths(version: str) -> tuple[Path, Path, Path]:
    release = HERE / f"release-{version}"
    return release, release / "bin" / "python", release / f"read-engine-{version}" / "bin" / "evermatter-read"


def local_wheels(folder: Path, version: str) -> dict[str, Path]:
    files = {}
    for name, prefix, suffix in (
        ("evermatter", "evermatter", "-py3-none-any.whl"),
        ("evermatter-core", "evermatter_core", "manylinux2014_x86_64.whl"),
    ):
        matches = list(folder.glob(f"{prefix}-{version}-*{suffix}" if name != "evermatter" else f"{prefix}-{version}{suffix}"))
        if len(matches) != 1:
            stop(f"proof requires one {name} wheel for {version} in {folder}")
        files[name] = matches[0].resolve()
    return files


def install(version: str, proof_wheels: Path | None = None) -> None:
    release, python, engine = paths(version)
    if proof_wheels is None:
        wheels = {name: published(name, version, end) for name, end in (
            ("evermatter", "-py3-none-any.whl"), ("evermatter-core", "manylinux2014_x86_64.whl"))}
        files = {name: fetched(HERE / "wheels", *found) for name, found in wheels.items()}
    else:
        if release.exists():
            stop("the proof requires a fresh release directory")
        files = local_wheels(proof_wheels, version)
    manifest_wheels = {name: {"file": file.name, "sha256": sha(file)} for name, file in files.items()}
    if not python.exists():
        subprocess.run([UV, "venv", "--quiet", "--python", "3.13", str(release)], env=ENVIRONMENT, check=True)
    # With the part that encodes a query: a search and a recall find by meaning, and both sides need the same library for it.
    subprocess.run([UV, "pip", "install", "--quiet", "--python", str(python), "--only-binary", ":all:",
                    f"{files['evermatter']}[embeddings-onnx]", "snowballstemmer==3.1.0", "onnxruntime==1.27.0"], env=ENVIRONMENT, check=True)
    packages = next(release.glob("lib/python*/site-packages")) / "evermatter"
    has_installer = (packages / "read_engine_install.py").exists()
    if not engine.exists() and (proof_wheels is not None or not has_installer):
        # The proof builds the wheel from the release source. Published wheels use the release's publisher check.
        engine.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with zipfile.ZipFile(files["evermatter-core"]) as wheel:
            (inside,) = [name for name in wheel.namelist() if name.endswith("/evermatter-read")]
            engine.write_bytes(wheel.read(inside))
        engine.chmod(0o700)
        print("PROOF local wheels" if proof_wheels is not None else
              "this release has no installer for the engine, so its publisher was not checked")
    if not engine.exists():
        done = subprocess.run([str(python), "-I", "-m", "evermatter.read_engine_install"], env=ENVIRONMENT, cwd=release, check=False,
                              capture_output=True, text=True)
        if not engine.exists():
            stop(f"the release's own installer brought no engine: {(done.stdout + done.stderr).strip()[-600:]}")
    with zipfile.ZipFile(files["evermatter-core"]) as wheel:
        (inside,) = [name for name in wheel.namelist() if name.endswith("/evermatter-read")]
        with wheel.open(inside) as binary:
            expected = hashlib.file_digest(binary, "sha256").hexdigest()
        if expected != sha(engine):
            stop("the installed engine is not the program from the supplied wheel")
    note = {"version": version, "origin": "local-proof" if proof_wheels is not None else "pypi",
            "wheels": manifest_wheels, "engine_sha256": sha(engine), "python": tree(packages)}
    manifest = HERE / f"release-{version}.json"
    temporary = manifest.with_suffix(".new")
    temporary.write_text(json.dumps(note, indent=1) + "\n")
    temporary.replace(manifest)
    print(f"INSTALLED {version}")


def tree(packages: Path) -> str:
    """One hash over every source file of the installed package."""
    total = hashlib.sha256()
    for file in sorted(packages.rglob("*.py")):
        total.update(f"{file.relative_to(packages)} {sha(file)}\n".encode())
    return total.hexdigest()


def verify(version: str) -> None:
    release, python, engine = paths(version)
    file = HERE / f"release-{version}.json"
    if not file.exists():
        stop(f"release {version} is not installed: run `{HERE}/night.sh prepare {version}`")
    note = json.loads(file.read_text())
    if note.get("origin") == "local-proof" and not os.environ.get("NIGHT_PROOF_WHEELS"):
        stop("the local proof release is only for the runner")
    if not engine.is_file() or sha(engine) != note["engine_sha256"]:
        stop("the engine is not the one that was installed")
    if tree(next(release.glob("lib/python*/site-packages")) / "evermatter") != note["python"]:
        stop("the installed Python package was changed")
    said = subprocess.run([str(engine), "--version"], capture_output=True, text=True, check=False, env=ENVIRONMENT).stdout
    if version not in said.split():
        stop(f"the engine says {said.strip()!r}, and {version} was asked for")
    done = subprocess.run([str(python), "-IB", str(HERE / "tool" / "replay_service.py"), "check", "--release", str(release), "--version", version],
                          capture_output=True, text=True, check=False, env={**ENVIRONMENT, "PYTHONDONTWRITEBYTECODE": "1"})
    if done.returncode:
        stop(f"this release does not fit the replay: {done.stderr.strip().splitlines()[-1] if done.stderr.strip() else done.returncode}")
    print(done.stdout.strip(), file=sys.stderr)
    print(hashlib.sha256(json.dumps(note, sort_keys=True).encode()).hexdigest())


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "install-proof":
        install(sys.argv[2], Path(sys.argv[3]))
    elif len(sys.argv) == 3 and sys.argv[1] in ("install", "verify"):
        {"install": install, "verify": verify}[sys.argv[1]](sys.argv[2])
    else:
        raise SystemExit(__doc__)

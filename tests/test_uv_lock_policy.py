from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
UV_VERSION = "0.11.28"


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_release_please_keeps_root_package_version_locked() -> None:
    project = tomllib.loads(_read("pyproject.toml"))
    project_version = project["project"]["version"]
    release_config = json.loads(_read("release-please-config.json"))
    extra_files = release_config["packages"]["."]["extra-files"]

    assert {"type": "generic", "path": "uv.lock"} in extra_files

    match = re.search(
        r'\[\[package\]\]\nname = "evermatter"\n'
        r'version = "(?P<version>[^"]+)"(?P<suffix>[^\n]*)',
        _read("uv.lock"),
    )
    assert match is not None
    assert match.group("version") == project_version
    assert "x-release-please-version" in match.group("suffix")


def test_release_please_keeps_cellctl_lock_on_the_root_package_version() -> None:
    # cellctl's dev group takes the root package by path, so its lock records that version and
    # `uv lock --check` there fails after a release unless the release PR bumps it too.
    release_config = json.loads(_read("release-please-config.json"))
    assert {"type": "generic", "path": "infra/cellctl/uv.lock"} in release_config["packages"]["."]["extra-files"]

    match = re.search(
        r'\[\[package\]\]\nname = "evermatter"\n'
        r'version = "(?P<version>[^"]+)"(?P<suffix>[^\n]*)',
        _read("infra/cellctl/uv.lock"),
    )
    assert match is not None
    assert match.group("version") == tomllib.loads(_read("pyproject.toml"))["project"]["version"]
    assert "x-release-please-version" in match.group("suffix")


def test_uv_writer_version_is_pinned_across_repository_surfaces() -> None:
    project = tomllib.loads(_read("pyproject.toml"))

    assert project["tool"]["uv"]["required-version"] == f"=={UV_VERSION}"
    assert f"ARG UV_VERSION={UV_VERSION}" in _read("Dockerfile")
    assert f"UV_VERSION={UV_VERSION}" in _read("infra/tool-versions.env")
    assert f'UV_VERSION: "{UV_VERSION}"' in _read(
        ".github/workflows/hosted-infrastructure.yml"
    )
    for dockerfile in ("infra/cellctl/Dockerfile", "infra/key-custodian/Dockerfile", "infra/release-verifier/Dockerfile"):
        assert f"'uv=={UV_VERSION} --hash=" in _read(dockerfile), dockerfile


def test_ci_checks_and_never_rewrites_the_root_lockfile() -> None:
    ci = _read(".github/workflows/ci.yml")
    assert "run: uv lock --check" in ci

    for workflow in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for line_number, line in enumerate(
            workflow.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if re.search(r"\buv run\b", line):
                # `uv run --no-project` reads no project lock, so it cannot rewrite uv.lock.
                assert "uv run --frozen" in line or "uv run --no-project" in line, (
                    f"{workflow.relative_to(ROOT)}:{line_number} may rewrite uv.lock"
                )


def test_cloud_python_images_share_one_pinned_base() -> None:
    """A base-image bump in one Dockerfile must not leave the key custodian, which
    holds the key-creating credential, or the release verifier on an older base."""
    pinned = re.search(r"^PYTHON_SLIM_IMAGE=(\S+)$", _read("infra/tool-versions.env"), re.M)
    assert pinned is not None

    for dockerfile in ("infra/cellctl/Dockerfile", "infra/key-custodian/Dockerfile", "infra/release-verifier/Dockerfile"):
        assert f"ARG PYTHON_IMAGE={pinned.group(1)}\n" in _read(dockerfile), dockerfile
    assert f'PYTHON_IMAGE = "{pinned.group(1)}"' in _read(
        "infra/cloud-rehearsal/src/cloud_rehearsal/build.py"
    )


def test_torchaudio_is_never_built_for_another_cuda_version_than_torch() -> None:
    # torchaudio refuses to import beside a torch built for another CUDA version, and speechbrain
    # imports it, so the voice embedder failed and every recording lost its named speakers.
    # PyPI's Linux torchaudio is a CUDA build whose version carries no `+cu` label, so a torchaudio
    # beside a CUDA torch must come from a PyTorch index: a CPU build, or torch's own CUDA build.
    packages = tomllib.loads(_read("uv.lock"))["package"]
    torchaudio = [package for package in packages if package["name"] == "torchaudio"]
    cuda_torch = [
        package for package in packages
        if package["name"] == "torch" and "+cu" in package["version"]
    ]
    assert cuda_torch and torchaudio

    for torch in cuda_torch:
        cuda_build = torch["version"].partition("+")[2]
        for fork in torch["resolution-markers"]:
            beside = [
                package for package in torchaudio
                if "resolution-markers" not in package or fork in package["resolution-markers"]
            ]
            assert [package["version"].partition("+")[2] for package in beside] in (["cpu"], [cuda_build]), (
                f"torchaudio {[package['version'] for package in beside]} installs beside "
                f"torch {torch['version']} where {fork}"
            )


def test_the_stemmer_is_the_one_whose_stems_the_read_engine_holds() -> None:
    """Catches an install with another stemmer: the engine then hands every search and recall back to Python."""
    ported = re.search(r'VERSION: &str = "([^"]+)"', _read("native/read-engine/src/search/stem.rs")).group(1)
    project = tomllib.loads(_read("pyproject.toml"))["project"]
    assert [need for need in project["dependencies"] if need.startswith("snowballstemmer")] == [f"snowballstemmer=={ported}"]

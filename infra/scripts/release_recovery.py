#!/usr/bin/env python3
"""Recover release bytes and producer evidence before publishing discovery tags.

Conflicting immutable bytes stop publication to prevent replacement. A false
conflict delays release recovery; the release maintainer resolves the evidence.
Registry outages remain retryable errors and never block a dry run.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from packaging.utils import (
    InvalidSdistFilename,
    InvalidWheelFilename,
    canonicalize_name,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import Version

# GitHub's image attestation protocol fixes this predicate and these field formats.
SLSA_PREDICATE = "https://slsa.dev/provenance/v1"
# PyPI's JSON API can trail the first upload of a new project by more than a minute, so
# qualification observes it with a bounded backoff that fits inside the job timeout.
PYPI_OBSERVATION_PAUSES = (10, 20, 30, 60, 60, 60, 60)


def _digest(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    # OCI SHA256 digests use a fixed lowercase hexadecimal format.
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ValueError(f"{label} must be a sha256 digest")
    return value


def _run_number(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    # GitHub Actions run IDs and attempts are positive decimal protocol fields.
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise ValueError(f"{label} must be a positive decimal string")
    return value


def _verified_statements(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or not value:
        raise ValueError("attestation verification output must contain verification results")
    statements: list[dict[str, object]] = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("attestation verification result is malformed")
        verification_result = entry.get("verificationResult")
        if not isinstance(verification_result, dict):
            raise ValueError("attestation verification result is malformed")
        statement = verification_result.get("statement")
        if not isinstance(statement, dict):
            raise ValueError("attestation verification output statement is malformed")
        statements.append(cast(dict[str, object], statement))
    return statements


def _require_verified_subject(
    statement: dict[str, object], name: str, digest: str, *, label: str
) -> None:
    subjects = statement.get("subject")
    if not isinstance(subjects, list) or len(subjects) != 1 or not isinstance(subjects[0], dict):
        raise ValueError("verified statement must contain exactly one subject")
    subject = cast(dict[str, object], subjects[0])
    expected_digest = digest.removeprefix("sha256:")
    if set(subject) != {"name", "digest"} or subject["name"] != name:
        raise ValueError(f"verified statement subject does not equal {label}")
    subject_digest = subject["digest"]
    if not isinstance(subject_digest, dict) or subject_digest != {"sha256": expected_digest}:
        raise ValueError(f"verified statement subject digest does not equal {label}")


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True).strip()


RELEASE_WORKFLOW = ".github/workflows/release-please.yml"
# Published releases never change and recovery runs from main against older tags, so both prefixes stay readable (new first).
IMAGE_RECEIPT_PREFIXES = ("evermatter-image-", "exomem-image-")
# Release tags use the fixed SemVer spelling that the release workflow declares.
RELEASE_TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?")


def is_release_run(workflow_run: dict, repository: str, tag: str, commit: str) -> bool:
    """Whether a workflow run is this repository's release workflow dispatched on `tag` at `commit`.

    Only such a run publishes a release, so only its evidence and its build cache are trusted.
    """

    return (
        RELEASE_TAG.fullmatch(tag) is not None
        and re.fullmatch(r"[0-9a-f]{40}", commit) is not None
        and workflow_run.get("path") == RELEASE_WORKFLOW
        and workflow_run.get("event") == "workflow_dispatch"
        and workflow_run.get("head_branch") == tag
        and workflow_run.get("head_sha") == commit
        and (workflow_run.get("head_repository") or {}).get("full_name") == repository
    )


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def project(tag: str) -> dict:
    return tomllib.loads(run("git", "show", f"{tag}:pyproject.toml"))["project"]


def package_names(package: dict) -> tuple[str, ...]:
    # The Evermatter rename (D3) publishes the same release twice: once under
    # the new distribution name and once under `exomem` so existing installs
    # keep resolving. Tags cut before the rename name `exomem` directly and
    # publish that one distribution only.
    names = [package["name"]]
    if package["name"] == "evermatter":
        names.append("exomem")
    return tuple(names)


def distribution_kind(filename: str, package: str, version: str) -> str | None:
    try:
        if filename.endswith(".whl"):
            name, parsed, _, _ = parse_wheel_filename(filename)
            kind = "wheel"
        else:
            name, parsed = parse_sdist_filename(filename)
            kind = "sdist"
    except (InvalidWheelFilename, InvalidSdistFilename):
        return None
    return kind if name == canonicalize_name(package) and parsed == Version(version) else None


def distributions_complete(names, packages: str | tuple[str, ...], version: str) -> bool:
    # These are the two distribution formats required by the release contract,
    # for every published distribution name.
    if isinstance(packages, str):
        packages = (packages,)
    return all(
        {distribution_kind(name, package, version) for name in names} >= {"wheel", "sdist"}
        for package in packages
    )


def missing_distributions(files: list[Path], urls: list[dict]) -> list[Path]:
    published = {row["filename"]: row["digests"]["sha256"] for row in urls}
    missing = []
    for path in files:
        if path.name not in published:
            missing.append(path)
        elif published[path.name] != sha256(path):
            raise ValueError(f"immutable distribution differs: {path.name}")
    return missing


def pypi_files(package: str, version: str) -> list[dict]:
    try:
        with urllib.request.urlopen(
            f"https://pypi.org/pypi/{package}/{version}/json", timeout=30
        ) as response:
            return json.load(response)["urls"]
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return []
        raise


def release_pypi_files(packages: tuple[str, ...], version: str) -> list[dict]:
    return [row for package in packages for row in pypi_files(package, version)]


def compat_pyproject(original: str, name: str) -> str:
    """The release's pyproject.toml under the compatibility distribution name."""
    primary = tomllib.loads(original)["project"]["name"]
    # tomllib cannot write, so the rewrite is textual and the parse below checks it.
    # Self-referencing extras ("evermatter[image-codecs]") must name this distribution
    # too: otherwise installing an exomem extra pulls in evermatter, and the two
    # distributions then own the same module files.
    rewritten, count = re.subn(r'(?m)^name = "[^"]+"', f'name = "{name}"', original, count=1)
    rewritten = rewritten.replace(f'"{primary}[', f'"{name}[')
    project = tomllib.loads(rewritten)["project"]
    requirements = list(project.get("dependencies", [])) + [
        requirement
        for extra in project.get("optional-dependencies", {}).values()
        for requirement in extra
    ]
    if (
        count != 1
        or project["name"] != name
        or any(Requirement(r).name == primary for r in requirements)
    ):
        raise ValueError("compatibility build could not rewrite the project name")
    return rewritten


#: Where a wheel carries its release's locked dependency set: one PEP 751 file per
#: install profile, which `service_upgrade` stages from (`pylock.<profile>.toml`).
RELEASE_LOCK_DIR = "src/evermatter/_release_lock"


def release_profiles(source: Path) -> dict[str, str]:
    """The install profiles (name -> comma-separated extras) that `source` declares.

    Read from the `PROFILES` literal in `service_upgrade.py` with the parser, so the
    profile set lives in one place and the release tools need not import the package.
    """
    operator = source / "src" / "evermatter" / "service_upgrade.py"
    if not operator.is_file():
        return {}  # Earlier tags shipped no managed operator under this name.
    tree = ast.parse(operator.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "PROFILES" for target in node.targets
        ):
            profiles = ast.literal_eval(node.value)
            if isinstance(profiles, dict) and profiles and all(
                isinstance(key, str) and isinstance(value, str) for key, value in profiles.items()
            ):
                return profiles
    raise ValueError("service_upgrade.py declares no install profiles")


def write_release_locks(source: Path) -> list[str]:
    """Export `source`'s uv.lock as one pylock file per install profile, before its wheel is built.

    A managed release installs exactly these pins, so the served service runs the
    dependency set CI tested. A pylock file keeps each package's index, which the
    pinned CUDA torch needs and a requirements file cannot carry.
    """
    project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))
    artifacts = project.get("tool", {}).get("hatch", {}).get("build", {}).get("artifacts", [])
    # Read the tag's own packaging contract. Recovery also builds tags from before lock support.
    formats = {"toml": "pylock.toml", "txt": "requirements.txt"}
    target = source / RELEASE_LOCK_DIR
    names = []
    for extension, fmt in formats.items():
        if f"/{RELEASE_LOCK_DIR}/pylock.*.{extension}" not in artifacts:
            continue
        target.mkdir(parents=True, exist_ok=True)
        for profile, extras in release_profiles(source).items():
            name = f"pylock.{profile}.{extension}"
            command = [
                "uv", "export", "--frozen", "--format", fmt, "--no-header",
                "--no-default-groups", "--no-emit-project", "--project", str(source),
                "--output-file", str(target / name),
            ]
            for extra in filter(None, extras.split(",")):
                command += ["--extra", extra]
            run(*command)
            names.append(name)
    return names


def require_release_locks(wheel: Path, names: list[str]) -> None:
    """Refuse a freshly built wheel that lacks one of its release's lock files."""
    with zipfile.ZipFile(wheel) as archive:
        members = set(archive.namelist())
    package_dir = RELEASE_LOCK_DIR.removeprefix("src/")
    missing = [name for name in names if f"{package_dir}/{name}" not in members]
    if missing:
        raise ValueError(f"{wheel.name} does not carry its release lock files: {', '.join(missing)}")


def _build_distributions(tag: str, directory: Path, primary: str, missing: dict[str, list[str]]) -> None:
    # Build every format from one clean tag. A previous export in the checkout may
    # still contain profiles the tag removed, and Hatch includes ignored artefacts.
    with tempfile.TemporaryDirectory(prefix="release-build-") as temporary:
        archive = Path(temporary) / "source.tar"
        run("git", "archive", "--output", str(archive), tag)
        source = Path(temporary) / "source"
        source.mkdir()
        shutil.unpack_archive(archive, source)
        names = write_release_locks(source)
        pyproject = source / "pyproject.toml"
        original = pyproject.read_text()
        for name, kinds in missing.items():
            # Export before the rename: uv.lock names the primary distribution.
            pyproject.write_text(original if name == primary else compat_pyproject(original, name))
            for kind in kinds:
                before = set(directory.glob("*.whl"))
                run("uv", "build", f"--{kind}", "--out-dir", str(directory.resolve()), str(source))
                for wheel in set(directory.glob("*.whl")) - before:
                    require_release_locks(wheel, names)


def cloud_files(tag: str) -> dict[str, tuple[str, str]]:
    source = "plugins/cloud/generated"
    metadata = run("git", "show", f"{tag}:{source}/release.json")
    definition = json.loads(run("git", "show", f"{tag}:plugins/cloud/definition.json"))
    # Tags cut before the definition named its release assets used these names.
    mapping = definition.get("release_assets") or {
        "claude.zip": "exomem-cloud-claude.zip",
        "openai.zip": "exomem-cloud-openai.zip",
        "release.json": "exomem-cloud-release.json",
    }
    # An alias uploads an archive under its former name too, while a published link still
    # uses that name; the change that moves the link removes the alias.
    targets = [(name, target) for name, target in mapping.items()] + [
        (name, alias)
        for name, aliases in definition.get("release_asset_aliases", {}).items()
        for alias in aliases
    ]
    hashes = json.loads(metadata)["files"]
    return {
        target: (
            f"{source}/{name}",
            hashes[name]
            if name != "release.json"
            else hashlib.sha256(
                subprocess.check_output(["git", "show", f"{tag}:{source}/{name}"])
            ).hexdigest(),
        )
        for name, target in targets
    }


def release_assets(tag: str) -> list[dict]:
    return json.loads(run("gh", "release", "view", tag, "--json", "assets"))["assets"]


def download_release(tag: str, names: list[str], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    if names:
        args = ["gh", "release", "download", tag, "--dir", str(directory)]
        for name in names:
            args.extend(("--pattern", name))
        run(*args)


def merge_evidence(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for path in source.iterdir():
        if not path.is_file():
            continue
        target = destination / path.name
        if target.exists() and sha256(target) != sha256(path):
            raise ValueError(f"immutable retained evidence differs: {path.name}")
        if not target.exists():
            shutil.copyfile(path, target)


def download_artifact(artifact: dict, repository: str, directory: Path) -> None:
    """Download an immutable artifact ID, never a name shared by run attempts."""
    with tempfile.TemporaryDirectory() as temporary:
        archive = Path(temporary) / "artifact.zip"
        with archive.open("wb") as output:
            subprocess.run(
                ["gh", "api", f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"],
                stdout=output,
                check=True,
            )
        if artifact.get("digest") and artifact["digest"] != "sha256:" + sha256(archive):
            raise ValueError("immutable producer artifact digest differs")
        shutil.unpack_archive(archive, directory, format="zip")


def qualify_python(
    tag: str,
    source: str,
    run_id: str,
    attempt: str,
    directory: Path,
    *,
    verification_attempt: str | None = None,
) -> dict:
    """Qualify official Python bytes without waiting for unrelated image jobs."""
    run_id = _run_number(run_id, label="producer run")
    attempt = _run_number(attempt, label="producer attempt")
    verification_attempt = _run_number(verification_attempt or attempt, label="verification attempt")
    repository = os.environ["GITHUB_REPOSITORY"]
    if run("git", "rev-parse", f"{tag}^{{commit}}") != source:
        raise ValueError("tag source differs from the requested source")
    package = project(tag)
    if Version(package["version"]) != Version(tag.removeprefix("v")):
        raise ValueError("package version differs from release tag")
    identities = {}
    jobs = {}
    for selected_attempt in dict.fromkeys((attempt, verification_attempt)):
        identity = json.loads(
            run("gh", "api", f"repos/{repository}/actions/runs/{run_id}/attempts/{selected_attempt}")
        )
        if (
            identity.get("id") != int(run_id)
            or identity.get("run_attempt") != int(selected_attempt)
            or identity.get("repository", {}).get("full_name") != repository
            or not is_release_run(identity, repository, tag, source)
        ):
            raise ValueError("publisher producer identity differs from the requested release")
        identities[selected_attempt] = identity
        jobs[selected_attempt] = [
            job
            for page in json.loads(
                run(
                    "gh",
                    "api",
                    "--paginate",
                    "--slurp",
                    f"repos/{repository}/actions/runs/{run_id}/attempts/{selected_attempt}/jobs?per_page=30",
                )
            )
            for job in page["jobs"]
        ]
    # These are the two Python producer jobs in the publisher's closed job protocol.
    builds = [
        job
        for job in jobs[attempt]
        if job["name"] == "build-artifacts" and job["conclusion"] == "success"
    ]
    publications = [job for job in jobs[verification_attempt] if job["name"] == "publish-pypi"]
    if (
        len(builds) != 1
        or len(publications) != 1
        or publications[0]["conclusion"] not in ("success", "skipped")
    ):
        raise ValueError("Python producer jobs did not complete successfully")
    build = builds[0]
    # GitHub copies successful jobs into retries while retaining their original execution times.
    if datetime.fromisoformat(build["started_at"]) < datetime.fromisoformat(
        identities[attempt]["run_started_at"]
    ):
        raise ValueError(
            "Python build predates the requested producer attempt; pass its original attempt"
        )
    # This successful upload step excludes dry runs, including historical artifact names.
    if not any(
        step["name"] == "Upload missing artifacts to the GitHub release"
        and step["conclusion"] == "success"
        for step in build["steps"]
    ):
        raise ValueError("producer did not upload official release artifacts")
    artifacts = [
        artifact
        for page in json.loads(
            run(
                "gh",
                "api",
                "--paginate",
                "--slurp",
                f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100",
            )
        )
        for artifact in page["artifacts"]
        if artifact["name"] == "python-distributions"
        and not artifact["expired"]
        and artifact.get("workflow_run", {}).get("id") == int(run_id)
        and artifact.get("workflow_run", {}).get("head_sha") == source
        and build["started_at"] <= artifact["created_at"] <= build["completed_at"]
    ]
    if len(artifacts) != 1:
        raise ValueError("exact Python producer artifact is unavailable or ambiguous")
    artifact = artifacts[0]
    with tempfile.TemporaryDirectory(prefix="qualify-python-", dir=directory) as temporary:
        root = Path(temporary)
        original = root / "producer"
        download_artifact(artifact, repository, original)
        packages = package_names(package)
        files = [
            path
            for path in original.iterdir()
            if any(
                distribution_kind(path.name, name, package["version"]) for name in packages
            )
        ]
        names = {path.name for path in files}
        official_names = {
            asset["name"]
            for asset in release_assets(tag)
            if any(
                distribution_kind(asset["name"], name, package["version"]) for name in packages
            )
        }
        if (
            not distributions_complete(names, packages, package["version"])
            or official_names != names
        ):
            raise ValueError("official GitHub distributions differ from the complete producer set")
        official = root / "github"
        download_release(tag, sorted(names), official)
        if any(sha256(path) != sha256(official / path.name) for path in files):
            raise ValueError("immutable distribution differs between producer and GitHub")
        for pause in (*PYPI_OBSERVATION_PAUSES, None):
            urls = [
                row
                for row in release_pypi_files(packages, package["version"])
                if any(
                    distribution_kind(row["filename"], name, package["version"])
                    for name in packages
                )
            ]
            missing = missing_distributions(files, urls)
            if not missing:
                break
            if pause is None:
                raise ValueError(
                    "official PyPI distributions remain missing after bounded observation"
                )
            time.sleep(pause)
        if {row["filename"] for row in urls} != names:
            raise ValueError("official PyPI filenames differ from the producer set")
        for row in urls:
            target = root / row["filename"]
            with (
                urllib.request.urlopen(row["url"], timeout=30) as response,
                target.open("wb") as output,
            ):
                shutil.copyfileobj(response, output)
            if sha256(target) != row["digests"]["sha256"]:
                raise ValueError(f"immutable distribution differs: {target.name}")
        return {
            "tag": tag,
            "source_commit": source,
            "producer": {
                "repository": repository,
                "run_id": run_id,
                "run_attempt": attempt,
                "artifact_id": artifact["id"],
            },
            "verification": {
                "repository": repository,
                "run_id": run_id,
                "run_attempt": verification_attempt,
            },
            "distributions": [
                {"filename": path.name, "sha256": sha256(path)} for path in sorted(files)
            ],
            "python": {
                "state": "qualified",
                "observed_at": datetime.now(UTC).isoformat(),
                "source": "exact producer artifact and official GitHub/PyPI bytes",
            },
            "source_readiness": {"state": "unverified", "observed_at": None},
            "images": {"state": "unqualified", "reason": "independent image publication"},
            "consumer_verification": {"state": "unverified", "observed_at": None},
        }


def producer_artifacts(
    tag: str,
    commit: str,
    prefixes: tuple[str, ...],
    destination: Path,
    *,
    package: dict | None = None,
) -> None:
    repository = os.environ["GITHUB_REPOSITORY"]
    pages = json.loads(
        run(
            "gh",
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repository}/actions/workflows/{Path(RELEASE_WORKFLOW).name}/runs?head_sha={commit}&per_page=100",
        )
    )
    for page in pages:
        for producer in page["workflow_runs"]:
            if not is_release_run(producer, repository, tag, commit):
                continue
            artifacts = json.loads(
                run(
                    "gh",
                    "api",
                    "--paginate",
                    "--slurp",
                    f"repos/{repository}/actions/runs/{producer['id']}/artifacts?per_page=100",
                )
            )
            for batch in artifacts:
                for artifact in batch["artifacts"]:
                    if artifact["expired"] or not artifact["name"].startswith(prefixes):
                        continue
                    if package is not None:
                        if artifact["name"] != "python-distributions":
                            continue
                        jobs = json.loads(
                            run(
                                "gh",
                                "api",
                                "--paginate",
                                "--slurp",
                                f"repos/{repository}/actions/runs/{producer['id']}/jobs?filter=all&per_page=100",
                            )
                        )
                        # GitHub's closed step conclusions distinguish attempted publication
                        # from dry runs, including old runs with identical artifact names.
                        publication = any(
                            job["name"] == "build-artifacts"
                            and job["started_at"] <= artifact["created_at"] <= job["completed_at"]
                            and any(
                                step["name"] == "Upload missing artifacts to the GitHub release"
                                and step["conclusion"] in ("success", "failure", "cancelled")
                                for step in job["steps"]
                            )
                            for page in jobs
                            for job in page["jobs"]
                            if job.get("started_at") and job.get("completed_at")
                        )
                        if not publication:
                            continue
                    with tempfile.TemporaryDirectory() as temporary:
                        source = Path(temporary) / "files"
                        download_artifact(artifact, repository, source)
                        if package is not None:
                            packages = package_names(package)
                            files = [
                                p
                                for p in source.iterdir()
                                if any(
                                    distribution_kind(p.name, name, package["version"])
                                    for name in packages
                                )
                            ]
                            if not distributions_complete(
                                [p.name for p in files], packages, package["version"]
                            ):
                                continue
                            if any(
                                (destination / p.name).exists()
                                and sha256(destination / p.name) != sha256(p)
                                for p in files
                            ):
                                continue
                            for path in files:
                                if not (destination / path.name).exists():
                                    shutil.copyfile(path, destination / path.name)
                            return
                        merge_evidence(source, destination)


def prepare_distributions(tag: str, directory: Path, *, dry_run: bool) -> None:
    package = project(tag)
    packages = package_names(package)
    version = package["version"]
    if Version(version) != Version(tag.removeprefix("v")):
        raise ValueError("package version differs from release tag")
    directory.mkdir(parents=True, exist_ok=True)
    if not dry_run:
        assets = release_assets(tag)
        names = [
            a["name"]
            for a in assets
            if any(distribution_kind(a["name"], name, version) for name in packages)
        ]
        download_release(tag, names, directory)
        for row in release_pypi_files(packages, version):
            if not any(distribution_kind(row["filename"], name, version) for name in packages):
                continue
            target = directory / row["filename"]
            if not target.exists():
                urllib.request.urlretrieve(row["url"], target)
            if sha256(target) != row["digests"]["sha256"]:
                raise ValueError(f"immutable distribution differs: {target.name}")
        if not distributions_complete(
            [p.name for p in directory.iterdir()], packages, version
        ):
            producer_artifacts(
                tag,
                run("git", "rev-parse", f"{tag}^{{commit}}"),
                ("python-distributions",),
                directory,
                package=package,
            )
        if any(directory.iterdir()) and not distributions_complete(
            [p.name for p in directory.iterdir()], packages, version
        ):
            raise ValueError(
                "original publication distributions are incomplete; recover the producer artifact"
            )
    # uv owns the actual wheel/sdist filenames; never infer Python build tags.
    missing = {}
    for name in packages:
        kinds = {distribution_kind(p.name, name, version) for p in directory.iterdir()}
        if needed := [kind for kind in ("wheel", "sdist") if kind not in kinds]:
            missing[name] = needed
    if missing:
        _build_distributions(tag, directory, package["name"], missing)
    files = [
        p
        for p in directory.iterdir()
        if any(distribution_kind(p.name, name, version) for name in packages)
    ]
    if not distributions_complete([p.name for p in files], packages, version):
        raise ValueError("build did not produce all release distributions")
    if not dry_run:
        missing_distributions(files, release_pypi_files(packages, version))


def stage_cloud(tag: str, directory: Path) -> None:
    for target, (source, digest) in cloud_files(tag).items():
        if sha256(Path(source)) != digest:
            raise ValueError(f"Cloud archive differs from committed metadata: {source}")
        shutil.copyfile(source, directory / target)


# The read engine is an optional companion of the main package, with one wheel for each of these platforms.
ENGINE_PACKAGE = "evermatter-core"
ENGINE_PROJECT = "native/read-engine/pyproject.toml"
ENGINE_ARCHITECTURES = {"x86_64-unknown-linux-gnu": "x86_64", "aarch64-unknown-linux-gnu": "aarch64"}


def engine_version(tag: str) -> str | None:
    """The version of the engine package at `tag`, or None for a tag cut before the engine was published."""
    if not run("git", "ls-tree", "--name-only", tag, ENGINE_PROJECT):
        return None
    package = tomllib.loads(run("git", "show", f"{tag}:{ENGINE_PROJECT}"))["project"]
    if Version(package["version"]) != Version(tag.removeprefix("v")):
        raise ValueError("the read engine's version differs from the release tag")
    return package["version"]


def engine_target(filename: str, version: str) -> str | None:
    """The target of one of the engine's wheels, or None for any other file."""
    if distribution_kind(filename, ENGINE_PACKAGE, version) != "wheel":
        return None
    platforms = {tag.platform for tag in parse_wheel_filename(filename)[3]}
    for target, architecture in ENGINE_ARCHITECTURES.items():
        if all(p.startswith("manylinux") and p.endswith(f"_{architecture}") for p in platforms):
            return target
    return None


def engine_status(tag: str, *, dry_run: bool) -> dict:
    """Whether PyPI holds the engine's wheels, and the targets that no published wheel exists for yet.

    A wheel on the GitHub release is the original of its target, so that target is never built again. Every file on
    PyPI came from there, so `differs` names each one whose bytes are not those of the release's copy.
    """
    version = engine_version(tag)
    if version is None:
        return {"state": "not part of this release", "build": [], "differs": []}
    if dry_run:
        return {"state": "dry run", "build": list(ENGINE_ARCHITECTURES), "differs": []}
    names = [asset["name"] for asset in release_assets(tag) if engine_target(asset["name"], version)]
    rows = pypi_files(ENGINE_PACKAGE, version)
    with tempfile.TemporaryDirectory() as temporary:
        copies = [name for name in names if any(row["filename"] == name for row in rows)]
        download_release(tag, copies, Path(temporary))
        released = {name: sha256(Path(temporary) / name) for name in copies}
    differs = sorted(row["filename"] for row in rows if released.get(row["filename"]) != row["digests"]["sha256"])
    if differs:
        return {"state": "differs from the GitHub release", "build": [], "differs": differs}
    published = {engine_target(row["filename"], version) for row in rows}
    originals = {engine_target(name, version) for name in names}
    return {
        "state": "present" if published.issuperset(ENGINE_ARCHITECTURES) else "missing",
        "build": [target for target in ENGINE_ARCHITECTURES if target not in originals],
        "differs": [],
    }


def publish_engine(tag: str, directory: Path) -> list[Path]:
    """Keep new engine wheels on the GitHub release, then return the release's wheels that PyPI lacks.

    `directory` holds the wheels this run built. The release's own copy goes to PyPI, so a retry after a
    failed PyPI upload publishes the bytes of the first build.
    """
    version = engine_version(tag)
    if version is None:
        raise ValueError(f"{tag} has no read engine to publish")
    originals = {engine_target(asset["name"], version) for asset in release_assets(tag)}
    built = [path for path in sorted(directory.iterdir()) if engine_target(path.name, version)]
    upload_missing(tag, [path for path in built if engine_target(path.name, version) not in originals])
    names = [asset["name"] for asset in release_assets(tag) if engine_target(asset["name"], version)]
    release = directory / "release"
    download_release(tag, names, release)
    return missing_distributions(sorted(release.iterdir()), pypi_files(ENGINE_PACKAGE, version))


def upload_missing(tag: str, paths: Iterable[Path]) -> None:
    """Upload caller-selected assets without replacing existing release bytes."""
    assets = {a["name"]: a for a in release_assets(tag)}
    for path in sorted(paths):
        if not path.is_file():
            continue
        if path.name in assets:
            with tempfile.TemporaryDirectory() as temporary:
                download_release(tag, [path.name], Path(temporary))
                if sha256(Path(temporary) / path.name) != sha256(path):
                    raise ValueError(f"immutable release asset differs: {path.name}")
        else:
            run("gh", "release", "upload", tag, str(path))


def asset_status(tag: str) -> dict:
    package = project(tag)
    packages = package_names(package)
    assets = release_assets(tag)
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        expected_cloud = cloud_files(tag)
        names = [
            a["name"]
            for a in assets
            if a["name"] in expected_cloud
            or any(
                distribution_kind(a["name"], name, package["version"]) for name in packages
            )
        ]
        download_release(tag, names, directory)
        distributions = [
            p
            for p in directory.iterdir()
            if any(
                distribution_kind(p.name, name, package["version"]) for name in packages
            )
        ]
        complete = distributions_complete(
            [p.name for p in distributions], packages, package["version"]
        )
        cloud_complete = all(
            (directory / name).is_file() and sha256(directory / name) == digest
            for name, (_, digest) in expected_cloud.items()
        )
        try:
            urls = release_pypi_files(packages, package["version"])
            pypi_complete = complete and not missing_distributions(distributions, urls)
            pypi_state = "present" if pypi_complete else "missing"
        except (OSError, ValueError) as error:
            pypi_state = f"unknown ({error})"
        return {
            "assets": "present" if complete and cloud_complete else "missing",
            "pypi": pypi_state,
        }


def image_digest(reference: str) -> str | None:
    repository, tag = reference.removeprefix("ghcr.io/").rsplit(":", 1)
    credentials = base64.b64encode(
        f"{os.environ['GITHUB_ACTOR']}:{os.environ['GH_TOKEN']}".encode()
    ).decode()
    request = urllib.request.Request(
        f"https://ghcr.io/token?scope=repository:{repository}:pull",
        headers={"Authorization": f"Basic {credentials}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        answer = json.load(response)
    token = answer.get("token") if isinstance(answer, dict) else None
    if not isinstance(token, str) or not token:
        raise ValueError("registry token answer has no token")
    # OCI and Docker define this closed set of manifest media types.
    media_types = (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
    request = urllib.request.Request(
        f"https://ghcr.io/v2/{repository}/manifests/{tag}",
        method="HEAD",
        headers={"Authorization": f"Bearer {token}", "Accept": ",".join(media_types)},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            digest = response.headers["Docker-Content-Digest"]
            _digest(digest, label="registry manifest digest")
            return digest
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def verify_build_target(image: str, name: str) -> None:
    inspected = json.loads(
        run(
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            image,
            "--format",
            '{"images":{{json .Image}},"provenance":{{json .Provenance}}}',
        )
    )
    images, provenance = inspected["images"], inspected["provenance"]
    # Buildx exposes one SLSA object for a single platform, or a platform-keyed map.
    if isinstance(images, dict) and "architecture" in images and "os" in images:
        proofs = [provenance]
    elif (
        isinstance(images, dict)
        and images
        and isinstance(provenance, dict)
        and images.keys() == provenance.keys()
    ):
        proofs = list(provenance.values())
    else:
        raise ValueError(f"BuildKit provenance is missing an image platform: {image}")
    # cellctl's Dockerfile has an unnamed final stage; all other release targets are named.
    expected = "" if name == "cellctl" else name
    for proof in proofs:
        if not isinstance(proof, dict) or not isinstance(proof.get("SLSA"), dict):
            raise ValueError(f"BuildKit target provenance is unavailable: {image}")
        parameters = proof["SLSA"].get("invocation", {}).get("parameters")
        if not isinstance(parameters, dict):
            raise ValueError(f"BuildKit target parameters are unavailable: {image}")
        arguments = parameters.get("args")
        # BuildKit omits an empty argument map when the unnamed final stage is selected.
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict) or arguments.get("target", "") != expected:
            raise ValueError(f"BuildKit target differs from {name}: {image}")


RELEASE_CUTS = Path(__file__).resolve().parents[2] / ".github" / "release-cuts"
def gh_json(path: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(run("gh", "api", path)))


def build_cache_run(
    name: str, current_run: str, api: Callable[[str], dict[str, Any]] = gh_json
) -> str | None:
    """The newest release run whose artifact `name` may seed this release's build cache.

    A release image is built from that cache and then attested, so only a successful
    run of the release workflow, dispatched on a release tag at its commit in this
    repository, may supply it. A branch or another tag can carry a release tag's name, and
    a fork's run can carry the workflow's path, but neither can carry a release tag's
    commit without running the reviewed code there. A candidate that fails a check is
    skipped, so a planted artifact costs a cache miss and never supplies the cache.
    """

    repository = os.environ["GITHUB_REPOSITORY"]
    listing = api(f"repos/{repository}/actions/artifacts?name={name}&per_page=30")
    for artifact in listing.get("artifacts", []):
        run_id = str((artifact.get("workflow_run") or {}).get("id", ""))
        if artifact.get("expired") or not run_id or run_id == current_run:
            continue
        try:
            producer = api(f"repos/{repository}/actions/runs/{run_id}")
            if producer.get("conclusion") != "success":
                continue
            tag = producer.get("head_branch") or ""
            if not RELEASE_TAG.fullmatch(tag):
                continue
            target = api(f"repos/{repository}/git/ref/tags/{tag}")["object"]
            if target["type"] == "tag":
                target = api(f"repos/{repository}/git/tags/{target['sha']}")["object"]
        except (subprocess.CalledProcessError, KeyError, TypeError):
            continue
        if target.get("type") == "commit" and is_release_run(producer, repository, tag, target.get("sha") or ""):
            return run_id
    return None


def release_builder(tag: str) -> str:
    """The repository whose release workflow built `tag`.

    A release cut records the repository it ran in, and that repository's workflow signed
    the release's images under its own name. A repository move keeps old releases signed
    under the old name, so they verify against their builder, not against this repository.
    A tag with no cut record is built here.
    """

    if not RELEASE_TAG.fullmatch(tag):
        raise ValueError("release tag must use v followed by a SemVer version")
    record = RELEASE_CUTS / f"{tag}.json"
    if not record.exists():
        return os.environ["GITHUB_REPOSITORY"]
    builder = json.loads(record.read_text())["evidence"]["repository"]
    # GitHub owner/name format; the value names a repository, not a vocabulary entry.
    if not isinstance(builder, str) or not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", builder):
        raise ValueError("release cut record names no builder repository")
    return builder


def verify_image_bundle(bundle: Path, tag: str, commit: str, repository: str, name: str) -> str:
    envelope = json.loads(bundle.read_text())["dsseEnvelope"]
    statement = json.loads(base64.b64decode(envelope["payload"]))
    try:
        digest_hex = statement["subject"][0]["digest"]["sha256"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("image receipt subject digest is malformed") from error
    if not isinstance(digest_hex, str):
        raise ValueError("image receipt subject digest must be a non-empty string")
    digest = _digest("sha256:" + digest_hex, label="image receipt subject digest")
    _require_verified_subject(statement, repository, digest, label="release image")
    target = f"{repository}@{digest}"
    builder = release_builder(tag)
    verified = json.loads(
        run(
            "gh",
            "attestation",
            "verify",
            f"oci://{target}",
            "--bundle",
            str(bundle),
            "--repo",
            builder,
            "--signer-workflow",
            f"{builder}/{RELEASE_WORKFLOW}",
            "--signer-digest",
            commit,
            "--source-digest",
            commit,
            "--source-ref",
            f"refs/tags/{tag}",
            "--deny-self-hosted-runners",
            "--predicate-type",
            SLSA_PREDICATE,
            "--format",
            "json",
        )
    )
    for proof in _verified_statements(verified):
        _require_verified_subject(proof, repository, digest, label="release image")
        predicate = cast(dict, proof["predicate"])
        invocation = urlsplit(predicate["runDetails"]["metadata"]["invocationId"])
        prefix = f"/{builder}/actions/runs/"
        # The GitHub SLSA invocation URL is a fixed protocol, not a filename claim.
        if (
            invocation.scheme != "https"
            or invocation.netloc != "github.com"
            or not invocation.path.startswith(prefix)
            or invocation.query
            or invocation.fragment
        ):
            raise ValueError("signed producer invocation is not a repository Actions run")
        parts = invocation.path.removeprefix(prefix).split("/")
        if len(parts) != 3 or parts[1] != "attempts":
            raise ValueError("signed producer invocation has no exact attempt")
        run_id = _run_number(parts[0], label="signed producer run")
        attempt = _run_number(parts[2], label="signed producer attempt")
        expected = {
            f"{receipt_prefix}{name}-{commit}-{digest.removeprefix('sha256:')}-{run_id}-{attempt}.sigstore.json"
            for receipt_prefix in IMAGE_RECEIPT_PREFIXES
        }
        if bundle.name not in expected:
            raise ValueError("receipt locator differs from the signed producer invocation")
    verify_build_target(target, name)
    return digest


def family_assertion(
    bundle: Path | None, tag: str, commit: str, images: dict, name: str, *, directory: Path | None = None
) -> dict:
    """Bridge the existing full release check to the admission verifier's in-toto predicate."""
    # The plan determines families. This checks only the artifact filename's shape.
    if name not in images or not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError("family must name an image in the publication plan")
    repository = images[name]["ref"].rsplit(":", 1)[0]
    if bundle is not None:
        digest: str | None = verify_image_bundle(bundle, tag, commit, repository, name)
    elif directory is not None:
        digest, _ = recovered_image(name, repository, tag, commit, directory)
        if digest is None:
            raise ValueError("family assertion requires original verified image evidence")
    else:
        raise ValueError("family assertion requires original image evidence")
    profile = Path(__file__).resolve().parents[1] / "helm/platform/files/image-admission-v1.json"
    return {
        "repository": repository,
        "digest": digest,
        "predicateType": json.loads(profile.read_text())["familyPredicateType"],
        "predicate": {
            "family": name,
            "source": {
                "repository": release_builder(tag),
                "ref": f"refs/tags/{tag}",
                "commit": commit,
            },
        },
    }


def image_evidence(tag: str, commit: str, directory: Path) -> None:
    # These prefixes identify the release contract's image Sigstore receipts.
    names = [
        a["name"]
        for a in release_assets(tag)
        if a["name"].startswith(IMAGE_RECEIPT_PREFIXES)
    ]
    download_release(tag, names, directory)
    producer_artifacts(tag, commit, ("release-image-evidence-",), directory)


def recovered_image(
    name: str, repository: str, tag: str, commit: str, directory: Path
) -> tuple[str | None, list[Path]]:
    found: dict[str, list[Path]] = {}
    paths = sorted(
        path
        for prefix in IMAGE_RECEIPT_PREFIXES
        for path in directory.glob(f"{prefix}{name}-{commit}-*.sigstore.json")
    )
    for path in paths:
        digest = verify_image_bundle(path, tag, commit, repository, name)
        found[digest] = [path]
    if len(found) > 1:
        # Maintainers resolve conflicting producer receipts; guessing could retag an immutable release.
        raise ValueError(f"multiple verified digests for {name}; release remains incomplete")
    return next(iter(found.items()), (None, []))


def inspect_images(tag: str, images: dict, directory: Path, *, dry_run: bool) -> dict:
    if dry_run:
        return {
            name: {**entry, "publish": True, "state": "dry run"} for name, entry in images.items()
        }
    commit = run("git", "rev-parse", f"{tag}^{{commit}}")
    image_evidence(tag, commit, directory)
    for name, entry in images.items():
        repository = entry["ref"].rsplit(":", 1)[0]
        digest, files = recovered_image(name, repository, tag, commit, directory)
        aliases = {reference: image_digest(reference) for reference in entry["immutable_tags"]}
        entry.update(digest=digest, evidence=[str(p) for p in files], publish=False)
        if digest:
            if any(existing and existing != digest for existing in aliases.values()):
                raise ValueError(
                    f"immutable discovery tag differs from original evidence: {entry['ref']}"
                )
            complete = all(existing == digest for existing in aliases.values())
            if (
                entry.get("floating_tag")
                and run(
                    "gh",
                    "api",
                    f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/latest",
                    "--jq",
                    ".tag_name",
                )
                == tag
            ):
                complete = complete and image_digest(entry["floating_tag"]) == digest
            assets = {a["name"] for a in release_assets(tag)}
            entry["state"] = (
                "present" if complete and all(p.name in assets for p in files) else "missing"
            )
        elif any(aliases.values()):
            entry["state"] = "incomplete: immutable tag has no recoverable producer evidence"
        else:
            entry["state"] = "missing"
            entry["publish"] = True
    return images


def finish_images(tag: str, images: dict, directory: Path) -> None:
    commit = run("git", "rev-parse", f"{tag}^{{commit}}")
    incomplete = []
    recovered = {}
    aliases = {}
    # Check every image and alias before the first upload or tagging write.
    for name, entry in images.items():
        repository = entry["ref"].rsplit(":", 1)[0]
        digest, files = recovered_image(name, repository, tag, commit, directory)
        aliases[name] = {
            reference: image_digest(reference) for reference in entry["immutable_tags"]
        }
        if digest and any(existing and existing != digest for existing in aliases[name].values()):
            raise ValueError(
                f"immutable discovery tag differs from original evidence: {entry['ref']}"
            )
        if not digest:
            incomplete.append(name)
        if digest:
            recovered[name] = (digest, files)
    for name, (digest, files) in recovered.items():
        entry = images[name]
        repository = entry["ref"].rsplit(":", 1)[0]
        upload_missing(tag, files)
        for reference in entry["immutable_tags"]:
            if aliases[name][reference] is None:
                run(
                    "docker",
                    "buildx",
                    "imagetools",
                    "create",
                    "--prefer-index=false",
                    "--tag",
                    reference,
                    f"{repository}@{digest}",
                )
            if image_digest(reference) != digest:
                raise ValueError(f"discovery tag digest differs: {reference}")
        if (
            entry.get("floating_tag")
            and run(
                "gh",
                "api",
                f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/latest",
                "--jq",
                ".tag_name",
            )
            == tag
        ):
            reference = entry["floating_tag"]
            run(
                "docker",
                "buildx",
                "imagetools",
                "create",
                "--prefer-index=false",
                "--tag",
                reference,
                f"{repository}@{digest}",
            )
            if image_digest(reference) != digest:
                raise ValueError(f"floating tag digest differs: {reference}")
    if incomplete:
        raise ValueError(
            f"release incomplete; original producer evidence unavailable: {', '.join(incomplete)}"
        )


def join_image(repository: str, name: str, directory: Path) -> str:
    # The multi-platform release contract fixes these two native runtime platforms.
    platforms = ("linux/amd64", "linux/arm64")
    sources = []
    for platform in platforms:
        architecture = platform.removeprefix("linux/")
        digest = _digest(
            (directory / f"{name}-{architecture}.digest").read_text().strip(),
            label="native image digest",
        )
        sources.append(f"{repository}@{digest}")
    command = ["docker", "buildx", "imagetools", "create"]
    # Buildx adds one display newline; the remaining bytes are the manifest it pushes.
    raw = subprocess.check_output([*command, "--dry-run", *sources]).removesuffix(b"\n")
    index = json.loads(raw)
    if (
        index.get("schemaVersion") != 2
        or index.get("mediaType") != "application/vnd.oci.image.index.v1+json"
    ):
        raise ValueError("native image join must produce an OCI image index")
    manifests = index.get("manifests")
    if not isinstance(manifests, list) or not manifests:
        raise ValueError("native image index has no platform descriptors")
    runtime = []
    for descriptor in manifests:
        if not isinstance(descriptor, dict):
            raise ValueError("native image platform descriptor is malformed")
        _digest(descriptor.get("digest"), label="native image platform digest")
        if (
            descriptor.get("mediaType") != "application/vnd.oci.image.manifest.v1+json"
            or type(descriptor.get("size")) is not int
            or descriptor["size"] <= 0
        ):
            raise ValueError("native image platform descriptor has invalid media type or size")
        platform_info = descriptor.get("platform") or {}
        value = f"{platform_info.get('os')}/{platform_info.get('architecture')}"
        # BuildKit stores its provenance as unknown/unknown attestation manifests.
        if (
            value == "unknown/unknown"
            and descriptor.get("annotations", {}).get("vnd.docker.reference.type")
            == "attestation-manifest"
        ):
            continue
        runtime.append(value)
    if sorted(runtime) != list(platforms):
        raise ValueError("native image platforms must be exactly linux/amd64 and linux/arm64")
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    destination = f"{repository}@{digest}"
    run(*command, "--tag", destination, *sources)
    published = subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", "--raw", destination]
    ).removesuffix(b"\n")
    if published != raw:
        raise ValueError("published native image index differs from the validated bytes")
    verify_build_target(destination, name)
    return digest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    # Commands are this CLI's closed protocol, not authored vocabulary.
    parser.add_argument(
        "command",
        choices=(
            "assets",
            "distributions",
            "cloud",
            "upload",
            "upload-file",
            "pypi",
            "engine-status",
            "engine",
            "qualify-python",
            "images",
            "finish-images",
            "join-image",
            "image-family",
            "builder",
            "build-cache",
        ),
    )
    parser.add_argument("--tag", required=True)
    parser.add_argument("--directory", type=Path, default=Path("dist"))
    parser.add_argument("--file", type=Path, help="The one built file that upload-file publishes")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--image", help="Image role from the publication plan to join")
    parser.add_argument("--source", help="Exact release source commit for Python qualification")
    parser.add_argument("--run-id", help="Exact publisher run for Python qualification")
    parser.add_argument("--attempt", help="Original Python build attempt in the publisher run")
    parser.add_argument(
        "--verification-attempt",
        help="Publisher attempt checking Python publication; defaults to the original attempt",
    )
    parser.add_argument(
        "--bundle", type=Path, help="Original image provenance bundle for family verification"
    )
    parser.add_argument("--name", help="Build cache artifact that build-cache looks for")
    args = parser.parse_args()
    if args.command == "build-cache":
        if not args.name:
            parser.error("build-cache requires --name")
        print(build_cache_run(args.name, os.environ["GITHUB_RUN_ID"]) or "")
        return
    if args.command == "builder":
        print(release_builder(args.tag))
        return
    args.directory.mkdir(parents=True, exist_ok=True)
    if args.command == "qualify-python":
        if args.dry_run or not all((args.source, args.run_id, args.attempt)):
            parser.error("qualify-python requires --source, --run-id and --attempt, without --dry-run")
        receipt = qualify_python(
            args.tag, args.source, args.run_id, args.attempt, args.directory,
            verification_attempt=args.verification_attempt,
        )
        path = args.directory / "python-qualification.json"
        path.write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt))
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a") as output:
                output.write("### Python qualification\n\n```json\n" + json.dumps(receipt, indent=2) + "\n```\n")
    elif args.command == "assets":
        print(
            json.dumps(
                {"assets": "dry run", "pypi": "dry run"} if args.dry_run else asset_status(args.tag)
            )
        )
    elif args.command == "distributions":
        prepare_distributions(args.tag, args.directory, dry_run=args.dry_run)
    elif args.command == "cloud":
        stage_cloud(args.tag, args.directory)
    elif args.command == "upload":
        package = project(args.tag)
        packages = package_names(package)
        cloud = cloud_files(args.tag)
        upload_missing(
            args.tag,
            (
                path
                for path in args.directory.iterdir()
                if any(
                    distribution_kind(path.name, name, package["version"])
                    for name in packages
                )
                or path.name in cloud
            ),
        )
    elif args.command == "upload-file":
        # The release notes job's own step (scripts/release_notes_asset.py): one file, with no read of the tag's
        # distributions or Cloud archives, so a tag cut under an older layout can still be given its file.
        if args.file is None or not args.file.is_file():
            parser.error("upload-file requires --file to name a file that exists")
        upload_missing(args.tag, [args.file])
    elif args.command == "engine-status":
        print(json.dumps(engine_status(args.tag, dry_run=args.dry_run)))
    elif args.command in ("pypi", "engine"):
        if args.command == "engine":
            if args.dry_run:
                parser.error("engine uploads release assets and cannot run in a dry run")
            missing = publish_engine(args.tag, args.directory)
        else:
            package = project(args.tag)
            missing = missing_distributions(
                list(args.directory.iterdir()),
                release_pypi_files(package_names(package), package["version"]),
            )
        destination = args.directory / "missing"
        destination.mkdir()
        for path in missing:
            shutil.copyfile(path, destination / path.name)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write(f"publish={'true' if missing else 'false'}\n")
    elif args.command == "images":
        print(
            json.dumps(
                inspect_images(
                    args.tag, json.loads(os.environ["IMAGES"]), args.directory, dry_run=args.dry_run
                )
            )
        )
    elif args.command == "image-family":
        if args.dry_run or args.image is None:
            parser.error("image-family requires original evidence and a published image")
        result = family_assertion(
            args.bundle,
            args.tag,
            run("git", "rev-parse", f"{args.tag}^{{commit}}"),
            json.loads(os.environ["IMAGES"]),
            args.image,
            directory=args.directory,
        )
        path = args.directory / f"exomem-family-{args.image}.predicate.json"
        path.write_text(json.dumps(result.pop("predicate")) + "\n")
        result["predicatePath"] = str(path)
        print(json.dumps(result))
    elif args.command == "join-image":
        if args.dry_run:
            parser.error("join-image publishes an index and cannot run in a dry run")
        images = json.loads(os.environ["IMAGES"])
        if args.image not in images:
            parser.error("--image must name an image in the publication plan")
        print(join_image(images[args.image]["ref"].rsplit(":", 1)[0], args.image, args.directory))
    else:
        finish_images(args.tag, json.loads(os.environ["IMAGES"]), args.directory)


if __name__ == "__main__":
    main()

"""Find the build cache that an earlier release run left, and trust only a release's own.

A release run builds the FFmpeg and PyAV stage of the cloud image and keeps its BuildKit
cache as a run artifact. The next release reuses that artifact only when the run that made
it ran this repository's release workflow on a release tag's own commit. A branch can carry
a tag's name, and a fork's run can carry this workflow's path, but neither can carry the
commit a release tag points at without running the reviewed code at that commit.

Prints the id of the newest trusted run that holds the artifact, or nothing.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Callable

WORKFLOW = ".github/workflows/release-please.yml"

Api = Callable[[str], object]


def gh_api(path: str) -> object:
    return json.loads(subprocess.check_output(["gh", "api", path], text=True))


def tag_commit(api: Api, repository: str, tag: str) -> str | None:
    """The commit a tag points at, through an annotated tag; None when no such tag exists."""

    try:
        target = api(f"repos/{repository}/git/ref/tags/{tag}")["object"]
        if target["type"] == "tag":
            target = api(f"repos/{repository}/git/tags/{target['sha']}")["object"]
    except (subprocess.CalledProcessError, KeyError, TypeError):
        return None
    return target["sha"] if target.get("type") == "commit" else None


def trusted_run(api: Api, repository: str, name: str, current_run: str) -> str | None:
    # Newest first; a candidate that fails a check is skipped, so a planted artifact
    # can cost a cache miss but never supply the cache.
    listing = api(f"repos/{repository}/actions/artifacts?name={name}&per_page=30")
    for artifact in listing.get("artifacts", []):
        made_by = artifact.get("workflow_run") or {}
        run_id = str(made_by.get("id", ""))
        if artifact.get("expired") or not run_id or run_id == current_run:
            continue
        try:
            run = api(f"repos/{repository}/actions/runs/{run_id}")
        except subprocess.CalledProcessError:
            continue
        if (
            run.get("path") != WORKFLOW
            or run.get("event") != "workflow_dispatch"
            or (run.get("head_repository") or {}).get("full_name") != repository
        ):
            continue
        commit = run.get("head_sha")
        if commit and tag_commit(api, repository, run.get("head_branch", "")) == commit:
            return run_id
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--name", required=True, help="artifact name")
    parser.add_argument("--current-run", required=True)
    arguments = parser.parse_args()
    print(trusted_run(gh_api, arguments.repository, arguments.name, arguments.current_run) or "")


if __name__ == "__main__":
    main()

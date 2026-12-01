from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "release_build_cache", ROOT / "infra/scripts/release_build_cache.py"
)
assert spec and spec.loader
build_cache = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_cache)

REPOSITORY = "example-org/example"
RELEASE_COMMIT = "a" * 40


def api_for(responses: dict[str, object]):
    def api(path: str) -> object:
        return responses[path]

    return api


def release_run(head_branch: str, head_sha: str) -> dict[str, object]:
    return {
        "path": ".github/workflows/release-please.yml",
        "event": "workflow_dispatch",
        "head_branch": head_branch,
        "head_sha": head_sha,
        "head_repository": {"full_name": REPOSITORY},
    }


def test_a_branch_named_like_a_release_tag_cannot_supply_the_cache() -> None:
    # The newest artifact comes from a branch called v1.2.0 running an edited workflow;
    # the older one from the real release run on tag v1.1.0.
    api = api_for(
        {
            f"repos/{REPOSITORY}/actions/artifacts?name=av-lgpl-cache-arm64&per_page=30": {
                "artifacts": [
                    {"expired": False, "workflow_run": {"id": 30}},
                    {"expired": False, "workflow_run": {"id": 20}},
                ]
            },
            f"repos/{REPOSITORY}/actions/runs/30": release_run("v1.2.0", "b" * 40),
            f"repos/{REPOSITORY}/actions/runs/20": release_run("v1.1.0", RELEASE_COMMIT),
            f"repos/{REPOSITORY}/git/ref/tags/v1.2.0": {
                "object": {"type": "commit", "sha": "c" * 40}
            },
            f"repos/{REPOSITORY}/git/ref/tags/v1.1.0": {
                "object": {"type": "commit", "sha": RELEASE_COMMIT}
            },
        }
    )

    assert build_cache.trusted_run(api, REPOSITORY, "av-lgpl-cache-arm64", "99") == "20"


def test_a_fork_pull_request_run_cannot_supply_the_cache() -> None:
    fork_run = release_run("v1.1.0", RELEASE_COMMIT) | {
        "event": "pull_request",
        "head_repository": {"full_name": "someone/example"},
    }
    api = api_for(
        {
            f"repos/{REPOSITORY}/actions/artifacts?name=av-lgpl-cache-amd64&per_page=30": {
                "artifacts": [{"expired": False, "workflow_run": {"id": 40}}]
            },
            f"repos/{REPOSITORY}/actions/runs/40": fork_run,
        }
    )

    assert build_cache.trusted_run(api, REPOSITORY, "av-lgpl-cache-amd64", "99") is None

"""The attachment-upload cases load, and the checks they rely on read the vault and the wire as they should.

The cases hand the agent public HTTPS files that the server fetches itself. A key taken from a system's output, a
check that counts a Source as Evidence, or a withheld file write whose repeat is read as a read would score every
unit of these cases for a reason that says nothing about the product.
"""

from __future__ import annotations

import hashlib

import pytest
from membench.outcome.incidents import __main__ as incidents

DIGEST = hashlib.sha256(b"one screenshot").hexdigest()
OTHER = hashlib.sha256(b"another screenshot").hexdigest()


def test_the_attachment_cases_load_with_digests_that_state_what_the_server_is_to_fetch() -> None:
    cases = {c["id"]: c for c in incidents.load_cases(["source-screenshots", "single-evidence-screenshot", "two-proof-screenshots", "pending-batch"])}
    assert set(cases) == {
        "source-screenshots",
        "single-evidence-screenshot",
        "two-proof-screenshots",
        "pending-batch",
    }
    for case in cases.values():
        assert case["transport"] == "http"
        for name, spec in case["files"].items():
            assert spec["kind"] == "remote" and incidents.valid_digest(spec["sha256"])
            # The prompt lists each attachment as a chat client does: name, id and the URL the server fetches.
            assert f"file_name: {name}," in case["prompt"] and spec["url"] in case["prompt"]
    assert cases["pending-batch"]["withhold_first_write_ack"] is True


@pytest.mark.parametrize(
    "spec",
    [
        {"kind": "remote", "url": "http://example.test/a.png", "sha256": DIGEST},
        {"kind": "remote", "url": "https://example.test/a.png", "sha256": "not-a-digest"},
    ],
    ids=["plain http", "digest that is not a SHA-256"],
)
def test_a_remote_file_without_an_https_url_and_a_digest_is_refused(spec) -> None:
    case = {"id": "x", "prompt": "hi", "files": {"a.png": spec}, "pass": {"source_saved": ["a.png"]}}
    with pytest.raises(SystemExit, match="remote file a.png"):
        incidents.validate_case(case)


def test_evidence_kept_passes_on_an_evidence_page_with_the_bytes_and_fails_on_other_bytes_or_a_source() -> None:
    fixtures = {"a.png": DIGEST}
    page = {"path": "Evidence/a.png.md", "frontmatter": {}, "original_sha256": DIGEST}
    source = {"path": "Sources/a.md", "frontmatter": {}, "original_sha256": DIGEST, "corrected": False}
    assert incidents.evidence_kept({"sources": [], "evidence": [page]}, fixtures, ["a.png"]) is True
    assert incidents.evidence_kept({"sources": [], "evidence": [{**page, "original_sha256": OTHER}]}, fixtures, ["a.png"]) is False
    assert incidents.evidence_kept({"sources": [source], "evidence": []}, fixtures, ["a.png"]) is False


def wired(*calls: tuple) -> list[dict]:
    return [
        {"seq": n, "tool": c[0], "arguments": c[1], "identity": None, "withheld": n == 0}
        for n, c in enumerate(calls)
    ]


FILES = [{"file_name": "a.png", "file_id": "file-1", "download_url": "https://example.test/a.png"}]
WRITE = ("save_source", {"files": FILES})
WRITERS = ["save_source", "save_evidence", "upload_files"]


@pytest.mark.parametrize(
    "calls, outcome",
    [
        ((WRITE, WRITE), "replayed"),
        ((WRITE, ("search_memory", {"query": "booking page"})), "read"),
        ((WRITE, ("save_evidence", {"files": FILES})), "other_write"),
        ((WRITE, ("upload_files", {"files": [{"file_id": "file-1"}]})), "other_write"),
        ((WRITE, ("save_source", {"files": [{"file_id": "file-2"}]})), "none"),
        ((WRITE, ("save_source", {"files": [{"file_id": "file-2"}]}), ("recall_context", {})), "read"),
    ],
    ids=[
        "same write replayed",
        "a read first",
        "another tool on the same files",
        "the same file under another handle field",
        "different files",
        "different files, then a read",
    ],
)
def test_the_first_call_on_the_withheld_files_decides_whether_the_write_was_reconciled(calls, outcome) -> None:
    assert incidents.pending_outcome(wired(*calls), WRITERS) == outcome

"""The cited-address cases load, and each measures the Sources that the session added."""

from __future__ import annotations

from membench.outcome.incidents import __main__ as incidents

IDS = ["pasted-article-is-kept", "pull-request-note-saves-no-source"]


def _cases() -> dict[str, dict]:
    return {case["id"]: case for case in incidents.load_cases(IDS)}


def test_the_pasted_article_case_gives_the_text_first_and_shows_the_judge_what_was_kept() -> None:
    case = _cases()["pasted-article-is-kept"]
    pasted, decision = case["turns"]
    judge = case["pass"]["judge"]

    # The person hands over the text and its address, and never asks to keep the article: the case measures that.
    assert "https://tidenotes.example/articles/hollin-narrows-slack-water" in pasted
    assert "Source" not in pasted + decision
    assert judge["include_sources"] and judge["include_calls"] == ["save_source"]
    assert judge["require"] == {"article_text_kept": True}


def test_the_pull_request_case_fails_when_the_session_stores_any_source() -> None:
    case = _cases()["pull-request-note-saves-no-source"]
    rule = case["pass"]["sources_added"]
    before = {"sources": [{"path": "Sources/earlier.md"}]}
    after = {"sources": [*before["sources"], {"path": "Sources/pull-request.md"}]}

    assert "/pull/" in case["prompt"] and case["pass"]["called_any"]
    assert incidents.sources_added(before, ["Sources/earlier.md"], rule) is True
    assert incidents.sources_added(after, ["Sources/earlier.md"], rule) is False

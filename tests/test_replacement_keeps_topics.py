"""A replacing note keeps the topics of the note it replaces, or takes the ones the caller sends."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from test_sensitivity_capture import (  # noqa: F401  the fixture calls a tool as an agent does
    _page,
    agent,
)

NOTE = {
    "type": "insight", "unlinked_reason": "A standalone test note.",
    "content": "## Observations\n\n- [finding] Retries need bounded budgets #reliability\n",
}


def _topics(vault: Path, title: str) -> object:
    [page] = vault.rglob(f"{title}.md")
    return _page(vault, page.relative_to(vault).as_posix())[0].get("topics")


@pytest.mark.parametrize(
    ("fields", "kept"),
    [
        (None, ["retry-design", "queues"]),
        ({"topics": ["load-shedding"]}, ["load-shedding"]),
        ({"topics": "queues"}, ["queues"]),
        ({"topics": []}, []),
    ],
    ids=["not-sent", "new-key", "one-key", "cleared"],
)
def test_a_replacement_keeps_or_takes_topics(
    vault: Path, agent: Callable[..., dict], fields: dict | None, kept: list[str]  # noqa: F811
) -> None:
    saved = agent("create_note", {**NOTE, "title": "Retry policy", "fields": {"topics": ["retry-design", "queues"]}})
    assert "error" not in saved, saved

    replaced = agent("supersede_note", {
        **NOTE, "note": "Retry policy", "title": "Retry budget", "why": "The policy changed.",
        **({"fields": fields} if fields else {}),
    })

    assert "error" not in replaced, replaced
    assert _topics(vault, "Retry budget") == kept
    assert _topics(vault, "Retry policy") == ["retry-design", "queues"]


def test_topics_that_the_registry_does_not_hold_never_stop_a_replacement(
    vault: Path, agent: Callable[..., dict]  # noqa: F811
) -> None:
    page = vault / "Knowledge Base/Notes/Old policy.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: insight\ntitle: Old policy\ntopics: [Hand Written, 7]\n---\n\n# Old policy\n\n"
                    + NOTE["content"], encoding="utf-8")

    replaced = agent("supersede_note", {**NOTE, "note": "Old policy", "title": "New policy", "why": "It changed."})

    assert "error" not in replaced, replaced
    assert _topics(vault, "New policy") == ["Hand Written"]


def test_the_reply_of_a_save_names_the_file_that_a_long_title_gets(
    vault: Path, agent: Callable[..., dict]  # noqa: F811
) -> None:
    """A long title is cut for the file name, so the title alone does not find the file."""
    title = "Bounded retry budgets keep a slow queue from filling the workers of every other tenant that shares it"
    title += " on a busy day"
    saved = agent("create_note", {**NOTE, "title": title})
    replaced = agent("supersede_note", {**NOTE, "note": title, "title": f"Later {title}", "why": "It changed."})

    for reply in (saved, replaced):
        [adjusted] = [line for line in reply["warnings"] if line.startswith("FILENAME_ADJUSTED")]
        [page] = vault.rglob(adjusted.split("'")[1] + ".md")
        assert page.is_file()

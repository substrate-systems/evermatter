"""Remote activation instructions and the portable conversation reference."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

from evermatter import commands as commands_module
from evermatter import server

SCAFFOLD_SKILL = Path(__file__).resolve().parents[1] / "src/evermatter/_scaffold/_Schema/SKILL.md"
SCHEMA_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mcp_tool_schemas.json"


def test_the_instructions_ask_for_the_request_not_the_users_words() -> None:
    """The Claude plugin directory refuses a tool field that asks for the user's own
    messages copied word for word. Recall needs the request,
    not a byte-exact copy. The tool-schema fixture pins the field descriptions; the
    server instructions are checked here."""
    text = server.SERVER_INSTRUCTIONS
    assert "with their request as turn" in text
    assert "skip it if a hook injected this turn's context" in text
    # An assistant that only answers the message misses the date in it. It reads this text before its first call.
    assert "lasting fact, idea, decision, event or commitment inside another request" in text[:512]
    assert "`next_action`" in text


def test_no_published_description_uses_the_copying_words_the_directory_cites() -> None:
    """The Claude plugin directory's policy names "exact" and "do not paraphrase" as the wording that
    marks a field asking for the user's messages copied word for word. A regenerated snapshot
    that brings one back would fail the next directory scan, so the published text stays free
    of them. The list is the directory's two cited words plus two synonyms we add: a closed
    set of copying instructions, not a guess at meaning."""
    cited = ("exact", "verbatim", "word for word", "paraphrase")
    texts = [server.SERVER_INSTRUCTIONS]

    def collect(value: object) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "description" and isinstance(child, str):
                    texts.append(child)
                else:
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(json.loads(SCHEMA_FIXTURE.read_text(encoding="utf-8")))
    found = [(word, text) for text in texts for word in cited if word in text.lower()]
    assert found == []


def test_the_instructions_point_at_the_tool_and_stay_within_the_length_bound() -> None:
    """Orchestrator ruling on #1455: the guidance lives in the tool description;
    the instructions carry a short pointer and the 900-character bound stands."""
    text = server.SERVER_INSTRUCTIONS
    assert "in `conversation`" in text
    assert "never rewrite" not in text, "the full sentence belongs in the tool description"
    assert len(text) <= 900, len(text)


def test_the_instructions_still_say_what_the_server_is() -> None:
    """Ruling L1 on #1463: the identity sentence survives the compression."""
    text = server.SERVER_INSTRUCTIONS
    assert text.startswith("User's memory.")
    assert len(text) <= 900, len(text)


def test_the_instructions_ask_for_recall_before_an_ordinary_job() -> None:
    """A client without hooks did an ordinary job its own way, though the person had said how they want it."""
    assert "do jobs for or write as them (may've said how), call recall_context" in server.SERVER_INSTRUCTIONS


def test_initialize_requires_live_policy_before_sending_context() -> None:
    """Connection alone must not override an explicit-only engagement setting."""
    text = server.SERVER_INSTRUCTIONS
    assert "At engagement off, recall only when asked" in text


def test_initialize_carries_the_three_grounding_rules() -> None:
    """A client with no hook and no skill reads only this text, and each edit under the length bound can drop a rule."""
    text = server.SERVER_INSTRUCTIONS
    for rule in ("Check query_records purchases before", "Say what memory couldn't check", "Date remembered prices"):
        assert rule in text
    # Without it, a client that defers tool texts looks for a shared video on the web. The condition keeps the capture setting.
    assert "first save_source its url, if allowed" in text
    # Without it, a question about a public maker or product goes to a web search, which reads no video and is refused
    # by sites such as Reddit.
    assert "What's said online: memory, if listed search_public_transcripts, posts: read_public_page" in text


def test_initialize_keeps_the_clauses_that_canonical_specs_require() -> None:
    """A rewrite under the length bound dropped these once: agent-prominence-control and vault-skills require them."""
    text = server.SERVER_INSTRUCTIONS
    assert "at light, only their case, advice too" in text
    assert "Follow a fitting listed skill" in text


def test_initialize_limits_conversation_to_relevant_excerpts() -> None:
    """The compiler's input bounds are not consent to send unrelated earlier turns."""
    # Clients may review initialize instructions without expanding the tool.
    assert "relevant excerpts" in server.SERVER_INSTRUCTIONS
    assert "never the whole history" in inspect.getdoc(commands_module.op_activate_context)


ENGAGEMENT = SCAFFOLD_SKILL.parent / "references" / "engagement.md"
def test_the_engagement_reference_states_bounds_attachments_origin_and_no_attachment_reads() -> None:
    text = ENGAGEMENT.read_text(encoding="utf-8")
    section = text[text.index("## Passing the conversation to activation") :]
    section = section[: section.index("\n## ", 3)]
    for required in (
        "conversation",
        "240",  # focus bound
        "600",  # user entry bound
        "300",  # assistant entry bound
        "2,400",  # total bound
        "12",  # refs bound
        "optional",
        "attachment",
        "origin",
        "focus",
        "not part of the request",
        "reads no attachment",
        "current request",
    ):
        assert required in section, required


def test_the_scaffold_line_names_conversation_and_attachments_generically() -> None:
    text = SCAFFOLD_SKILL.read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if "also pass `conversation`" in line)
    assert "focus" in line and "attachment" in line and "current request" in line
    assert "call `recall_context` with the request." in text
    assert "Follow `next_action`" in text


def test_the_skill_rule_sits_where_a_chat_client_reads_it() -> None:
    """A chat client that loads no skills of its own reads the server instructions, and OpenAI's guidance keeps the
    key text in the first 512 characters. A later turn holds the catalogue and gets no pointer to it, so a skill
    sentence pushed past that point leaves those turns with no cue to open a fitting skill."""
    assert "listed skill" in server.SERVER_INSTRUCTIONS[:512]

"""The pure recap builder: bounds, refusals, and the deterministic shape.

A recap is what an agent says a conversation did, never the conversation.
Everything here runs before any write, and every refusal writes nothing.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re

import pytest

from evermatter import episode_capture as capture
from evermatter.episode_model import EpisodeError

WHEN = dt.datetime(2026, 5, 18, 9, 12, 33, tzinfo=dt.UTC)
KEY = "ep-" + "a1" * 16


def _prepare(**overrides: object) -> capture.Recap:
    args: dict[str, object] = {
        "episode": KEY,
        "subject": "Harbor Lamp purchase",
        "summary": "Chose the brass lamp; delivery date still open.",
        "worked_on": ["Compared two lamps for Project Alpha"],
        "decided": ["Buy the brass Harbor Lamp"],
        "open": ["Confirm the delivery date"],
        "said": ["I want the brass one, not the chrome."],
        "about": [],
        "client": None,
        "when": WHEN,
        "audience": "owner",
    }
    args.update(overrides)
    return capture.prepare(**args)


def _code(**overrides: object) -> str:
    with pytest.raises(EpisodeError) as error:
        _prepare(**overrides)
    return error.value.code


def test_a_recap_renders_its_sections_and_frontmatter() -> None:
    recap = _prepare(client="claude-code")

    assert recap.key == KEY
    assert recap.subject == "Harbor Lamp purchase"
    for heading in ("### Worked on", "### Decided", "### Open", "### Said"):
        assert heading in recap.body
    assert "- Buy the brass Harbor Lamp" in recap.body
    assert "- I want the brass one, not the chrome." in recap.body
    assert recap.frontmatter == {
        "summary": "Chose the brass lamp; delivery date still open.",
        "episode": KEY,
        "episode_digest": recap.digest,
        "client": "claude-code",
    }


def test_the_digest_and_slug_are_deterministic() -> None:
    first, second = _prepare(), _prepare()

    group = hashlib.sha256(f"owner\0{KEY}".encode()).hexdigest()[:12]
    assert first.digest == second.digest
    assert first.slug == second.slug
    assert first.slug == f"harbor-lamp-purchase-ep{group}-20260518t091233000000-{first.digest[:8]}"
    assert capture.filename_parts(f"2026-05-18-{first.slug}.md") == (
        group,
        "20260518t091233000000",
        first.digest[:8],
    )


def test_the_filename_group_is_scoped_by_audience() -> None:
    """One key, two audiences: two groups, so neither ever lists, supersedes or
    replays the other's revisions. The digest is the content's alone."""
    owner, other = _prepare(), _prepare(audience="client-b")

    assert owner.group == capture.key_group(KEY, "owner")
    assert other.group == capture.key_group(KEY, "client-b")
    assert owner.group != other.group
    assert f"-ep{owner.group}-" in owner.slug and f"-ep{other.group}-" in other.slug
    assert owner.digest == other.digest


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_retirement_candidate_preserves_raw_yaml_and_nested_fields(newline: str) -> None:
    """Retirement removal must not add a blank line or remove nested namesakes."""
    from evermatter.replace import _mark_superseded

    original = (
        "---\n# Preserve this comment and quoted scalar.\nsummary: 'A # literal'\n"
        "capture:\n  status: retained\n  updated: earlier\n  superseded_by: [unchanged]\n"
        "tags: [one, two]\n---\n\nOriginal α body.\n"
    ).replace("\n", newline)
    retired = _mark_superseded(original, "Later recap", "2026-09-21")
    assert retired != original
    assert capture.pre_retirement_content(retired) == original


def test_any_authored_change_moves_the_digest() -> None:
    base = _prepare().digest
    assert _prepare(summary="Chose the chrome lamp instead.").digest != base
    assert _prepare(open=[]).digest != base
    assert _prepare(subject="Harbor Lamp order").digest != base


def test_the_digest_ignores_when_it_was_recorded() -> None:
    later = WHEN + dt.timedelta(hours=3)
    assert _prepare(when=later).digest == _prepare().digest
    assert _prepare(when=later).slug != _prepare().slug


def test_an_absent_key_is_minted_and_a_supplied_one_must_be_canonical() -> None:
    minted = _prepare(episode=None)
    assert capture.EPISODE_KEY_RE.fullmatch(minted.key)
    assert minted.key != _prepare(episode=None).key
    for bad in ("ep-XYZ", "ep-" + "a" * 31, "episode-1", " " + KEY, KEY.upper()):
        assert _code(episode=bad) == "EPISODE_KEY_INVALID"


def test_the_hook_key_is_a_pure_function_of_client_and_session() -> None:
    key = capture.hook_key("claude-code", "session-1234")
    assert key == capture.hook_key("claude-code", "session-1234")
    assert key != capture.hook_key("codex", "session-1234")
    assert key == "ep-" + hashlib.sha256(
        b"exomem-episode-key-v1\x00claude-code\x00session-1234"
    ).hexdigest()[:32]
    assert capture.EPISODE_KEY_RE.fullmatch(key)


def test_a_recap_of_only_a_stated_fact_is_saved_and_reads_back() -> None:
    # Fails if a fact the person stated is refused as an empty recap, or cannot be read back once saved.
    recap = _prepare(worked_on=[], decided=[], open=[], said=["I have a maidenhair fern."])

    assert capture.parse(recap.body).said == ("I have a maidenhair fern.",)


def test_an_empty_record_is_refused_and_names_the_arguments_that_would_fill_it() -> None:
    """An agent that read only 'something worked on, decided...' had to guess which arguments to send."""
    with pytest.raises(EpisodeError) as error:
        _prepare(worked_on=[], decided=[], open=[], said=[])

    assert error.value.code == "EPISODE_EMPTY"
    assert all(f"`{argument}`" in str(error.value) for argument in ("worked_on", "decided", "open", "said"))


@pytest.mark.parametrize(
    "field, value",
    [
        ("said", ["bidi " + chr(0x202E) + " override"]),
        ("worked_on", ["bell" + chr(0x07) + "here"]),
        ("open", [""]),
        ("subject", "   "),
        ("summary", ""),
        ("worked_on", "not a list\nof items"),
        ("decided", [7]),
    ],
)
def test_controls_overrides_and_shapeless_values_are_refused(field: str, value: object) -> None:
    assert _code(**{field: value}) == "EPISODE_INVALID"


@pytest.mark.parametrize(
    "break_",
    ["\n", "\r\n", "\r", "\t", chr(0x2028), chr(0x2029)],
    ids=["LF", "CRLF", "CR", "tab", "U+2028", "U+2029"],
)
def test_a_line_break_inside_a_line_saves_as_a_space(break_: str) -> None:
    """The words survive the fold; a refusal would cost the person the whole recap."""
    recap = _prepare(
        subject=f"Harbor{break_}Lamp",
        summary=f"first part{break_}second part",
        decided=[f"first part{break_}second part"],
        said=[f"first part{break_}{break_}second part"],
    )

    assert recap.subject == "Harbor Lamp"
    assert recap.summary == "first part second part"
    assert recap.decided == ("first part second part",)
    assert "- first part second part\n" in recap.body
    assert recap.body.endswith("- first part second part")


def test_a_bidirectional_override_is_refused_by_field_item_and_code_point() -> None:
    with pytest.raises(EpisodeError) as error:
        _prepare(decided=["one", "two", "three " + chr(0x202E) + " reversed"])

    assert error.value.code == "EPISODE_INVALID"
    assert "decided item 3" in error.value.reason
    assert "U+202E" in error.value.reason


def test_a_long_recap_saves_in_full() -> None:
    """Long lines and long lists fit one body bound; only a reader that shows less clips."""
    summary = "s" * 600
    decided = [f"{index:02d} " + "d" * 397 for index in range(12)]
    said = [f"{index} " + "w" * 498 for index in range(5)]

    recap = _prepare(summary=summary, decided=decided, said=said)

    assert recap.summary == summary
    assert recap.decided == tuple(decided)
    for line in (*decided, *said):
        assert f"- {line}" in recap.body
    parsed = capture.parse(recap.body)
    assert parsed is not None
    assert parsed.sections["decided"] == tuple(decided)
    assert parsed.said == tuple(said)


@pytest.mark.parametrize(
    "field, value, named",
    [
        ("subject", "s" * 121, ["subject", "121", "120"]),
        ("decided", [f"item {index}" for index in range(21)], ["decided", "21", "20"]),
        (
            "about",
            [f"exomem://memory/00000000-0000-4000-8000-{i:012x}" for i in range(4)],
            ["about", "4", "3"],
        ),
    ],
    ids=["subject", "decided", "about"],
)
def test_each_capped_field_is_refused_with_its_size_and_cap(field: str, value: object, named: list[str]) -> None:
    with pytest.raises(EpisodeError) as error:
        _prepare(**{field: value})

    assert error.value.code == "EPISODE_TOO_LARGE"
    for word in named:
        assert word in error.value.reason


def test_a_body_past_the_bound_is_refused_with_the_bound_and_its_size() -> None:
    wide = chr(0x6F22) * 1000  # three UTF-8 bytes each
    with pytest.raises(EpisodeError) as error:
        _prepare(worked_on=[wide] * 6, decided=[wide] * 6)

    assert error.value.code == "EPISODE_TOO_LARGE"
    assert str(capture.MAX_BODY_BYTES) in error.value.reason
    stated = re.search(r"hold (\d+) bytes", error.value.reason)
    assert stated is not None and int(stated.group(1)) > capture.MAX_BODY_BYTES


def test_a_long_summary_counts_inside_the_body_bound() -> None:
    """The summary is stored beside the body, so it cannot escape the bound."""
    body_only = _prepare(worked_on=["x" * 30_000], summary="short")
    room = capture.MAX_BODY_BYTES - len(body_only.body.encode())

    assert _prepare(worked_on=["x" * 30_000], summary="s" * room).summary == "s" * room
    assert _code(worked_on=["x" * 30_000], summary="s" * (room + 1)) == "EPISODE_TOO_LARGE"


def test_a_recap_that_the_earlier_caps_accepted_keeps_its_bytes() -> None:
    """Pinned from the release before the caps changed: same body, digest and name, so the
    recorder sees an identical revision and writes nothing."""
    recap = _prepare(
        worked_on=["Compared two lamps for Project Alpha", "Read both spec sheets"],
        decided=["Buy the brass Harbor Lamp", "Skip the chrome one"],
        client="claude-code",
    )

    assert recap.digest == "395119c2ac311f977f7e4f93c79bd7d3ab2938a84774c7c6a159432d9934459c"
    assert recap.body == (
        "### Worked on\n\n- Compared two lamps for Project Alpha\n- Read both spec sheets\n\n"
        "### Decided\n\n- Buy the brass Harbor Lamp\n- Skip the chrome one\n\n"
        "### Open\n\n- Confirm the delivery date\n\n"
        "### Said\n\n- I want the brass one, not the chrome."
    )


def test_caps_hold_after_normalisation() -> None:
    """Surrounding whitespace is not a way to carry more than the cap."""
    assert _prepare(subject="  " + "s" * 120 + "  ").subject == "s" * 120
    assert _code(subject="s" * 121 + " ") == "EPISODE_TOO_LARGE"


@pytest.mark.parametrize(
    "field",
    ["said", "worked_on", "decided", "open"],
)
def test_a_credential_shaped_value_is_refused(field: str) -> None:
    secret = "sk-proj-" + "Ab3dE" * 10
    assert _code(**{field: [f"the key is {secret}"]}) == "EPISODE_CREDENTIAL"


def test_a_credential_shaped_subject_or_summary_is_refused() -> None:
    # Spelled in pieces so no scanner mistakes the fixture for a live token.
    token = "gh" + "p_" + "aB1cD2eF3gH4iJ5kL6mN7oP8qR9sT0uV1wX2"
    assert _code(subject=f"token {token}") == "EPISODE_CREDENTIAL"
    assert _code(summary=f"token {token}") == "EPISODE_CREDENTIAL"


def test_the_wire_takes_every_about_list_that_the_writer_takes() -> None:
    """Defect: the wire capped `about` at the unique page-ref cap, while the writer reads more entries and keeps the
    unique refs, so a recap that named one page twice was refused at the wire and never reached the writer."""
    from evermatter import public_tools

    ref = "exomem://memory/69b2b4d3-d4c3-4361-8714-91b8f1b1c0b1"
    about = [ref] * capture.MAX_ABOUT_ENTRIES

    assert _prepare(about=about).about == (ref,)
    wire = public_tools.SaveEpisode.model_validate({"summary": "s", "subject": "t", "worked_on": ["w"], "about": about})
    assert wire.about == about


def test_about_keeps_page_refs_deduplicated_and_sets_aside_what_names_no_page() -> None:
    ref = "exomem://memory/69b2b4d3-d4c3-4361-8714-91b8f1b1c0b1"
    recap = _prepare(about=[ref, ref])
    assert recap.about == (ref,)
    # Never on the shared page: the recorder's ledger holds them.
    assert "about" not in recap.frontmatter
    assert ref not in recap.body
    assert recap.digest != _prepare().digest
    # Clients copied recall's project anchors and map refs into about; the recap must not be lost over them.
    mixed = _prepare(about=[ref, "project:harbor", "Knowledge Base/Notes/x.md"])
    assert mixed.about == (ref,)
    assert mixed.about_refused == ("project:harbor", "Knowledge Base/Notes/x.md")
    assert mixed.digest == recap.digest


def test_an_invalid_client_label_is_dropped_not_refused() -> None:
    """Attribution is optional; a malformed label never costs the record."""
    recap = _prepare(client="Claude Code!")
    assert recap.client is None
    assert "client" not in recap.frontmatter
    assert _prepare(client="codex").client == "codex"


def test_the_subject_slug_falls_back_when_nothing_ascii_survives() -> None:
    recap = _prepare(subject="!!! ...")
    assert recap.slug.startswith("episode-ep")


@pytest.mark.parametrize(
    "label",
    [
        # Spelled in pieces so no scanner mistakes the fixture for a live token.
        "sk-" + "abcdefghijklmnopqrstuvw",
        "sk-proj-" + "Ab3dE" * 10,
    ],
)
def test_a_credential_shaped_client_label_is_refused(label: str) -> None:
    """The label is written to the page too, so it is scrubbed like prose;
    one that fits the label pattern is otherwise a valid-looking label."""
    assert _code(client=label) == "EPISODE_CREDENTIAL"


def test_unicode_spaces_collapse_so_every_accepted_line_is_one_the_writer_takes() -> None:
    nbsp, narrow = chr(0xA0), chr(0x202F)
    recap = _prepare(
        subject=f"Harbor{narrow}Lamp  purchase",
        summary=f"Chose{nbsp}the brass  lamp;{narrow}delivery still open.",
        worked_on=[f"Compared{nbsp}two   lamps"],
        said=[f"I want{nbsp}{nbsp}the brass one."],
    )

    assert recap.subject == "Harbor Lamp purchase"
    assert recap.summary == "Chose the brass lamp; delivery still open."
    assert recap.frontmatter["summary"] == recap.summary
    assert "- Compared two lamps" in recap.body
    assert "- I want the brass one." in recap.body


def test_the_order_token_never_goes_back_past_the_newest_revision() -> None:
    """Revisions are ordered by this token alone, so a clock that steps back
    must still yield a token after the newest revision already on disk."""
    assert capture.order_token(WHEN) == "20260518t091233000000"
    assert capture.order_token(WHEN, after="20260517t000000000000") == "20260518t091233000000"
    assert capture.order_token(WHEN, after="20260518t120000000000") == "20260518t120000000001"
    assert capture.order_token(WHEN, after="20260518t091233000000") == "20260518t091233000001"
    assert capture.order_token(WHEN, after="20261231t235959999999") == "20270101t000000000000"
    recap = _prepare()
    later = recap.slug_at("20260518t120000000001")
    assert capture.filename_parts(f"2026-05-18-{later}.md") == (
        recap.group,
        "20260518t120000000001",
        recap.digest[:8],
    )
    assert recap.slug_at("20260518t091233000000") == recap.slug


def test_a_rendered_recap_parses_back_to_its_fields() -> None:
    """`parse` is `_render`'s inverse, so coverage reads exactly what the agent recorded."""
    recap = _prepare(decided=["Buy the brass Harbor Lamp", "Skip the chrome one"])

    parsed = capture.parse(recap.body)

    assert parsed is not None
    assert parsed.sections == {
        "worked_on": ("Compared two lamps for Project Alpha",),
        "decided": ("Buy the brass Harbor Lamp", "Skip the chrome one"),
        "open": ("Confirm the delivery date",),
    }
    assert parsed.said == ("I want the brass one, not the chrome.",)


def test_a_recap_stored_with_quoted_statements_still_parses() -> None:
    """Recaps written before the Said section became a list quote each item and stay on
    disk unchanged; coverage must still read their Decided lines."""
    recap = _prepare(said=["Wants the brass lamp.", "Delivery before Friday."])
    quoted = recap.body.replace("- Wants the brass lamp.\n- Delivery before Friday.", "> Wants the brass lamp.\n\n> Delivery before Friday.")
    assert quoted != recap.body

    parsed = capture.parse(quoted)

    assert parsed is not None
    assert parsed.sections["decided"] == ("Buy the brass Harbor Lamp",)
    assert parsed.said == ("Wants the brass lamp.", "Delivery before Friday.")


@pytest.mark.parametrize(
    "edit",
    [
        lambda body: body + "\n\nA paragraph a person added later.",
        lambda body: body.replace("- Buy the", "-  Buy the"),
    ],
    ids=["prose the renderer never writes", "spacing the renderer would normalise"],
)
def test_a_body_that_is_not_rendered_output_is_not_parsed(edit) -> None:
    """A hand-written note that borrows the headings must not yield claims."""
    assert capture.parse(edit(_prepare().body)) is None

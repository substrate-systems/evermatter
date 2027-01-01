"""The page that keeps a typed secret whole, because the person asked for it.

A save with `keep_secret` stores the typed text as it came and marks its Source page with
`kept_on_request: true`. The mark is what a reader goes by: a card number has no shape that the reply
filter knows, and a short password or a login code has none at all. So the two readers that turn a
page's bytes into text for a reply or an index (`find_corpus.parse_page` and the semantic parse) give
a marked page no body, and one read gives it back: `read_page`, to a caller without any restriction
(`egress`). The Rust read engine refuses a page that holds the mark's key, so Python answers for it.

ChatGPT neither keeps nor reads such a text, because OpenAI's rules for apps do not allow it. An app that Evermatter
Cloud gives the tool list for OpenAI's directory keeps none either; Codex among them still reads one. `chatgpt_calls`
and `may_ask_to_keep` are the two places that know this; delete them and their callers when the rule goes.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import re
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any, BinaryIO

from ..cli_ops import OpError
from . import capture_redaction

#: The front-matter key of the mark. It counts on a Source page only, whoever wrote it there, and on that page
#: after a promotion to Evidence or a move to Trash, which copies the bytes with the mark.
FIELD = "kept_on_request"

#: What a reader gets in place of the text, from every door but the owner's `read_page`.
WITHHELD_NOTE = (
    "This page keeps a text that the person asked to keep whole. This reply does not show the text: "
    "only read_page does, to an app that signs in as the owner of this memory, and never in ChatGPT."
)

_TEXT_WITH_THE_SAVE = "The text is kept with this save, and no reply shows it. Finish the save by its reference."

#: What a refusal and a cut say to an agent whose person asked to keep the text.
ROUTE = "To keep a secret that the person asked to keep, send it as `content` of save_source with options.keep_secret: true."

#: Why an import does not take such a page as its file.
NOT_IMPORTED = (
    "this page keeps a text that the person asked to keep whole, so its text is not imported; "
    "an app that signs in as the owner of this memory reads it with read_page"
)

_CHATGPT_REFUSAL = (
    "OpenAI does not allow this app to keep a password, a card number or another secret, so nothing "
    "was saved. Another app that is connected to this memory can keep it."
)


def mark_line() -> str:
    """The front-matter line of a new marked page, with a random value in a comment.

    Replies and logs carry hashes of a page's file. When a short code is all that a reader does not know of the page,
    such a hash would let them find it. The random value prevents that. It is a comment, so no reader that parses the
    front matter can show it.
    """
    return f"{FIELD}: true  # {secrets.token_hex(16)}"


def refuse_mark_in_evidence(stream: BinaryIO) -> str | None:
    """Why a Markdown file may not be stored as Evidence, or None.

    A Markdown original is a page of its own, so a text that brings the mark along would switch the reply filter off for
    itself and leave every search. Only a `save_source` call with the option makes a marked page. The text is parsed as
    the page readers parse it, with every line ending turned into LF first.
    Front matter that does not end within the bound is refused, because a reader may still find the mark in it.
    """
    from .. import runtime_resources, vault

    limit = runtime_resources.SEMANTIC_SOURCE_MAX_BYTES
    start = stream.read(limit)
    text = vault.markdown_lf(start.decode("utf-8", errors="replace"))
    match = vault.frontmatter_match(text)
    # A match that takes the whole read may end at a line that the bound cut short.
    if len(start) == limit and (match.start(2) == len(text) if match else vault.opens_frontmatter_fence(text)):
        return f"its front matter does not end within {limit // 2**20} MiB. Shorten it"
    if not holds_mark(vault.parse_frontmatter(text)[0]):
        return None
    return f"the text sets `{FIELD}`, which only save_source with options.keep_secret may set. Remove that line"


#: A line that sets the mark, in any spelling that YAML takes, behind any indent, quote or stray character.
_SETS_MARK = re.compile(  # nosemgrep: ep-word-regex -- YAML's own spellings of a true value for one fixed field
    rf"^[^\w\n]*{FIELD}[\"']?\s*:\s*(?:!!bool\s+)?[\"']?(?:true|yes|on)\b", re.IGNORECASE | re.MULTILINE,
)
#: The line that `mark_line` writes. A text can quote one, so it counts only where the page's writer puts no text.
_OWN_LINE = re.compile(rf"{FIELD}[\"']?\s*:\s*[\"']?true\b[\"']?\s*#\s*[0-9a-f]{{32}}\b", re.IGNORECASE)


#: The first heading that follows an empty line. The writer puts the title there, and each captured text below it.
_TITLE = re.compile(r"(?:\A|\n)[ \t\r]*\n#{1,6}[ \t]")


def holds_mark(frontmatter: object) -> bool:
    """Whether a page's front matter, as `with_mark` gives it, carries the mark, before its folder is known."""
    return isinstance(frontmatter, Mapping) and frontmatter.get(FIELD) is True


def with_mark(frontmatter: Any, front: str | None, text: str) -> Any:
    """A page's parsed front matter with the mark, when the page holds it in a form that the parse did not see.

    One typing error must not open the text. `front` is the front matter block, or None when the page shows none: a
    line above the fence, a space behind it or a missing dash is enough for that, and then each line of the page counts.
    Inside the block every line that sets the mark counts, also when YAML reads it as a part of another value or a later
    line says otherwise. The line that the server wrote counts anywhere in a block that does not read, and between an
    earlier end of the block and the title. A title or a text that quotes that line marks nothing. To drop the mark, a
    person removes the line.
    """
    if FIELD not in text or holds_mark(frontmatter):
        return frontmatter
    if _SETS_MARK.search(text if front is None else front) is None and not _own_line_outside_the_text(front, text):
        return frontmatter
    return {**(frontmatter if isinstance(frontmatter, Mapping) else {}), FIELD: True}


def _own_line_outside_the_text(front: str | None, text: str) -> bool:
    if front is None:
        return _OWN_LINE.search(text) is not None
    if _OWN_LINE.search(front) is not None and not readable_block(front):
        return True
    rest = text[text.find(front) + len(front):]
    title = _TITLE.search(rest)
    return _OWN_LINE.search(rest[: title.start()] if title else rest) is not None


def marked(rel_path: str | Path, frontmatter: object) -> bool:
    """Whether the page at this vault-relative path is a Source that keeps its text on request."""
    if not holds_mark(frontmatter):
        return False
    from .. import trash_metadata, vault

    path = Path(rel_path).as_posix()
    return vault.in_append_only_tree(path) is not None or trash_metadata.is_trash_path(path)


def marked_text(rel_path: str | Path, markdown: str) -> bool:
    """`marked`, from a page's own Markdown."""
    if FIELD not in markdown:
        return False
    from .. import vault

    return marked(rel_path, vault.parse_frontmatter(vault.markdown_lf(markdown))[0])


def marked_bytes(rel_path: str | Path, raw: bytes) -> bool:
    """`marked`, from the first bytes of a file whose front matter may be long, damaged or in another encoding.

    Bytes that hold the field in front matter that cannot be read count as marked: the text must not be shown while
    nobody can tell.
    """
    if FIELD.encode() not in raw:
        return False
    from .. import vault

    text = vault.markdown_lf(raw.decode("utf-8", errors="replace").lstrip("\ufeff"))
    try:
        return marked(rel_path, vault.parse_frontmatter(text, custody=True)[0])
    except vault.FrontmatterError:
        return text.startswith("---") or holds_mark(with_mark({}, None, text))


def without_text(rel_path: str | Path, markdown: str) -> str:
    """A page's own Markdown for a reader that scans it raw: a marked page has its front matter alone."""
    if not marked_text(rel_path, markdown):
        return markdown
    from .. import vault

    # The mark is read with its line ends brought to one form, so a page that needs that is cut in that form.
    if (match := vault.frontmatter_match(markdown)) is None:
        markdown = vault.markdown_lf(markdown)
        match = vault.frontmatter_match(markdown)
    # A block that does not read as front matter may hold the text: a later `---` line of the text can have ended it.
    return markdown[: match.start(2)] if match is not None and readable_block(match.group(1)) else ""


def readable_block(front: str) -> bool:
    """Whether a front matter block reads as one mapping, so that it holds no part of the page's text."""
    from .. import vault

    try:
        return isinstance(vault.yaml_safe_load(front), dict)
    except vault.FRONTMATTER_PARSE_ERRORS:
        return False


def version_salt(markdown: str, frontmatter: object) -> str | None:
    """The mark line of a page that keeps its text, for a digest over the page's parsed parts, or None.

    The line's comment holds the page's random value, which a parse drops, and without it the digest would tell a
    short code to anyone who tries them all.
    """
    if not holds_mark(frontmatter):
        return None
    from .. import vault

    return "\n".join(line for line in vault.markdown_lf(markdown).split("\n") if _SETS_MARK.match(line) or _OWN_LINE.search(line))


# --------------------------------------------------------------------------- the save


def checked_option(value: object) -> bool | None:
    """The option as sent, or None when it was left out."""
    if value is None or isinstance(value, bool):
        return value
    raise ValueError("INVALID_KEEP_SECRET: options.keep_secret must be true or false")


def require_typed_text(*, content: object, others: Mapping[str, object]) -> None:
    """Refuse the option on a call whose text is not typed `content`: a file or a passage keeps the ordinary rule."""
    sent = [name for name, value in others.items() if value not in (None, (), [], False)]
    if sent:
        raise ValueError(
            f"INVALID_KEEP_SECRET: keep_secret keeps the typed `content` of one save; remove {', '.join(sent)}, "
            "or remove keep_secret"
        )
    if not (isinstance(content, str) and content.strip()):
        raise ValueError("INVALID_KEEP_SECRET: keep_secret needs the text to keep in `content`")


def cut_field(value: Any, field: str, warnings: list[str]) -> Any:
    """A field beside the kept text (a title, a reason, a list of tags) with the known shapes cut."""
    if isinstance(value, list):
        return [cut_field(item, field, warnings) for item in value]
    if not isinstance(value, str) or not value:
        return value
    redaction = capture_redaction.redact(value)
    if redaction.removed:
        warning = capture_redaction.warning(field, redaction.removed)
        if warning not in warnings:
            warnings.append(warning)
    return redaction.text


def _sent(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments of a call as the intake holds it, with the public tool's `options` beside the others."""
    options = arguments.get("options")
    if isinstance(options, str):  # a client that sent the object as its JSON text, which the call is refused for
        with contextlib.suppress(ValueError):
            options = json.loads(options)
    return {**(options if isinstance(options, Mapping) else {}), **arguments}


def may_keep_text(arguments: Mapping[str, Any]) -> bool:
    """Whether a call's own arguments, in either form that the intake holds, may ask to keep its text whole.

    A correction that leaves the option out is one only when its page is marked, which the arguments do not say.
    """
    sent = _sent(arguments)
    option = sent.get("keep_secret")
    return option not in (None, False) or option is None and sent.get("correction") is not None


#: The fields that hold an object with settings, which some clients send as its JSON text.
_BAGS = ("options", "arguments", "fields")


def _asked(value: object) -> bool:
    """Whether a public call sends the option as true, in its own field or in any object that the call holds."""
    if isinstance(value, (list, tuple)):
        return any(_asked(each) for each in value)
    if not isinstance(value, Mapping):
        return False
    return value.get("keep_secret") not in (None, False) or any(
        _asked(_object(each) if name in _BAGS else each) for name, each in value.items())


def _object(value: object) -> object:
    if isinstance(value, str):
        with contextlib.suppress(ValueError, RecursionError):
            return json.loads(value)
    return value


def settle_refused_call(error: Exception, arguments: Mapping[str, Any]) -> None:
    """What the refusal of a public call that asks to keep a secret says and leaves behind.

    The option belongs in one place of one tool. Anywhere else the refusal names that place, and leaves no copy of the
    text, because the agent sends it again there. A call with the option in its place is kept to be finished, except
    from an app that cannot send the option, where no secret waits either.
    """
    if not _asked(arguments):
        return
    offered = may_ask_to_keep()
    command, leaf = getattr(error, "command", None), getattr(error, "kept_leaf", None)
    in_place = (
        isinstance(leaf, Mapping) and _sent(leaf).get("keep_secret") not in (None, False)
        and "keep_secret" in inspect.signature(command.leaf).parameters
    )
    if in_place and offered:
        return
    error.nothing_to_keep = True  # type: ignore[attr-defined]
    if not in_place and offered:
        error.message = f"{error.message} {ROUTE}"  # type: ignore[attr-defined]
        error.args = (f"{error.code}: {error.message}",)  # type: ignore[attr-defined]


def shown_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments that the receipt of a waiting or a failed save shows: no text that may be a kept secret.

    With the option, the call may have been refused because the text stood in a field where it does not belong, so
    the receipt shows the title alone. A correction without it shows the rest of its arguments.
    """
    if not may_keep_text(arguments):
        return dict(arguments)
    if _sent(arguments).get("keep_secret") is None:
        texts = {name: _TEXT_WITH_THE_SAVE for name in ("content", "passages") if arguments.get(name)}
        options = arguments.get("options")
        return {**arguments, **texts, **({"options": shown_arguments(options)} if isinstance(options, Mapping) else {})}
    title = arguments.get("title")
    return {
        **({"title": receipt_title(arguments, title)} if isinstance(title, str) else {}),
        "content": _TEXT_WITH_THE_SAVE,
        "options": {"keep_secret": True},
    }


def receipt_title(arguments: Mapping[str, Any], title: str) -> str:
    """The title that a waiting or a failed save is listed by, cut as the page's own title is."""
    return capture_redaction.redact(title).text if may_keep_text(arguments) else title


def _counted(count: int, one: str, many: str) -> str:
    return one if count == 1 else f"{count} {many}"


def _readers() -> str:
    """Which apps can read the kept text, for the sentence at the save."""
    from .. import cloud_cell
    from .principal import remote_owner_binding_state

    if cloud_cell.cloud_mode_enabled() or remote_owner_binding_state() == "active":
        return "Every app that is signed in to this memory can read it, except ChatGPT"
    return (
        "Every app on the computer that runs this memory can read it; an app that signs in from outside "
        "sees only the title"
    )


def kept_sentence(kept: capture_redaction.Kept) -> str:
    """What the save kept whole and who can read it, in the words the agent repeats."""
    kinds = []
    if kept.cards:
        kinds.append(_counted(kept.cards, "one card number", "card numbers"))
    if kept.credentials:
        kinds.append(_counted(kept.credentials, "one password or key", "passwords or keys"))
    what = " and ".join(kinds) or "the text"
    return (f"Kept whole on request: {what}. {_readers()}. A search finds the page by its title alone, and no "
            "assistant can remove it")


#: The reply of the correction that drops the mark: what the server cuts, what it cannot know, and what stays.
MARK_DROPPED = (
    "The new page is an ordinary page, so a search shows its text. Card numbers and long keys are cut from it; "
    "a short password or a login code is not, because nothing tells it apart from other text. The earlier page "
    "still keeps the whole text"
)
#: The same for a correction whose new original is a file: a file's bytes never change, so nothing is cut from it.
MARK_DROPPED_FOR_A_FILE = (
    "The file is stored as it came, with any password, code or card number in it, and a search shows the text that is "
    "read from it. The earlier page still keeps its whole text"
)
MARK_DROPPED_NEXT = "To show the text of the earlier page, call read_page with options.follow_corrections: false."


# --------------------------------------------------------------------------- the one read


def bearer_free(text: str) -> str:
    """The kept text with only a sign-in token of Evermatter hidden, which no reply shows."""
    return capture_redaction.keep(text).text


def with_text(reply: Mapping[str, Any], markdown: str) -> dict[str, Any]:
    """The owner's read of a marked page with its text, which the reply filter has not seen and must not see."""
    from .. import vault

    return {**reply, "body": bearer_free(vault.parse_frontmatter(vault.markdown_lf(markdown))[1])}


def title_only(reply: Mapping[str, Any]) -> dict[str, Any]:
    """A read of a marked page by a restricted caller or by ChatGPT: what names the page, and why there is no text.

    The hashes and the rest of the front matter go too: a reader could try every short code against a hash.
    """
    from .. import vault

    named = {name: reply[name] for name in ("path", "ref", "id") if name in reply}
    title = vault.resolve_display_title(reply["frontmatter"], "", str(reply["path"]))
    return {**named, "title": title, FIELD: True, "body": "", "note": WITHHELD_NOTE}


# --------------------------------------------------------------------------- ChatGPT


def chatgpt_calls() -> bool:
    """Whether ChatGPT calls: an app that names itself so, or any app but Codex on the tool list for OpenAI's directory.

    On a personal server an app that names itself otherwise is not caught.
    """
    from .. import capabilities, command_surface, privacy_log

    family = privacy_log.client_family(command_surface.mcp_caller_identity()["client_name"])
    return family == "chatgpt" or family != "codex" and capabilities.current_tool_list() == capabilities.OPENAI_LIST


def may_ask_to_keep() -> bool:
    """Whether the calling app can send the option: not ChatGPT, and no app that gets the tool list for OpenAI's directory."""
    from .. import capabilities

    return not chatgpt_calls() and capabilities.current_tool_list() != capabilities.OPENAI_LIST


def chatgpt_refusal(vault_root: Path, arguments: Mapping[str, Any]) -> Exception | None:
    """The refusal of a keep-secret save from an app that may keep none, or None.

    It runs when the call arrives, so a busy save is refused before it can wait: the queue replays a save without the
    app that sent it. A correction names its page, so the page's own mark decides, and a correction of a page that
    cannot be read gets that refusal now. Neither refusal keeps the input of the call.
    """
    from .. import write_intake

    option = arguments.get("keep_secret")
    correction = arguments.get("correction")
    if option is False or option is None and correction is None or write_intake.intake_replay_running() or may_ask_to_keep():
        return None
    refusal: Exception = OpError(
        "KEEP_SECRET_NOT_ALLOWED",
        _CHATGPT_REFUSAL,
        "Tell the person why in one line. Do not send the text again from this app.",
        details={"status": "terminal", "committed": False},
    )
    if option is None:
        from .. import source_corrections

        try:
            if not source_corrections.names_kept_secret(vault_root, correction):
                return None
        except Exception:  # noqa: BLE001 - whatever the reason, the correction's own refusal answers
            try:
                source_corrections.prepare_correction(vault_root, correction)
            except Exception as error:  # noqa: BLE001 - as above
                refusal = error
            else:
                return None
    refusal.nothing_to_keep = True  # type: ignore[attr-defined]
    return refusal

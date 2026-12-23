"""The packaged upload block: its constants, its normal form and its digest.

The skill ships one POSIX `sh` and `curl` block in a fenced code block of
`references/upload-block.md`. The block holds `@@NAME@@` placeholders for every protocol constant, so each
constant lives once, in `upload_sessions.py` and the ticket modules. Packaging fills them through
`package_skills.render_shipped_markdown`, then fills the SHA-256 of the filled block into the skill's run command
and its first characters into the name of the private file.
The run command hashes the agent's private copy of the block and runs it only on a match.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from markdown_it import MarkdownIt

DIGEST_PLACEHOLDER = "@@UPLOAD_BLOCK_SHA256@@"
#: The start of that digest, in the name of the private file: two skill versions on one machine never share a file.
NAME_PLACEHOLDER = "@@UPLOAD_BLOCK_NAME@@"
NAME_CHARS = 12
#: The fence that holds the block. The run command's own fence is plain `sh`, so the two never mix.
BLOCK_INFO = "sh upload-block"
#: A filled value lands inside single quotes, so none of these may appear in it.
_UNSAFE = frozenset("'\"`$\\\n\r")


def constants() -> dict[str, str]:
    """Each placeholder name with the value that its owner module holds now."""
    from . import cloud_origin, upload_handoff, upload_sessions, wire_headers

    refusal, refusal_renamed = wire_headers.spellings(upload_handoff.SESSION_REFUSAL_HEADER)
    return {
        "ONE_REQUEST_BYTES": str(upload_sessions.DEFAULT_SINGLE_REQUEST_BYTES),
        "PART_BYTES": str(upload_sessions.PART_BYTES),
        "TUS_VERSION": upload_sessions.TUS_VERSION,
        "SECRET_HEADER": upload_sessions.SECRET_HEADER,
        "STATE_HEADER": upload_sessions.STATE_HEADER,
        "STATE_SAVED": upload_sessions.STATE_SAVED,
        "STATE_ALREADY_SAVED": upload_sessions.STATE_ALREADY_SAVED,
        "STATE_HELD": upload_sessions.STATE_HELD,
        "STATE_COMMITTED": upload_sessions.COMMITTED,
        "STATE_RECEIVING": upload_sessions.RECEIVING,
        "STATE_VERIFYING": upload_sessions.VERIFYING,
        "STATE_COMMITTING": upload_sessions.COMMITTING,
        "SESSIONS_PATH": upload_sessions.SESSIONS_PATH,
        "SESSION_GONE": upload_sessions.SESSION_GONE,
        "SESSION_AUTHORITY_ENDED": upload_handoff.SESSION_AUTHORITY_ENDED,
        "REFUSAL_HEADER": refusal,
        "REFUSAL_HEADER_RENAMED": refusal_renamed,
        "SENT_UNKNOWN": upload_handoff.SENT_UNKNOWN,
        "TICKET_PERSONAL": upload_handoff.TOKEN_PREFIX,
        "TICKET_PERSONAL_RESUMABLE": upload_handoff.RESUMABLE_PREFIX,
        "TICKET_CLOUD": cloud_origin.TOKEN_PREFIX,
        "TICKET_CLOUD_RESUMABLE": cloud_origin.RESUMABLE_TOKEN_PREFIX,
        "NONCE_CHARS": str(upload_handoff.NONCE_CHARS),
        "MAX_TOKEN_CHARS": str(cloud_origin.MAX_TOKEN_CHARS),
    }


def block(markdown: str) -> str:
    """The block of a reference in its normal form: LF endings and exactly one final newline."""
    found = [token.content for token in MarkdownIt().parse(markdown)
             if token.type == "fence" and token.info.strip() == BLOCK_INFO]
    if len(found) != 1:
        raise RuntimeError(f"a reference holds {len(found)} upload blocks; it must hold one")
    return found[0].replace("\r", "").rstrip("\n") + "\n"


def prose(markdown: str) -> str:
    """The reference without the block's fence; the text unchanged when it holds none.

    The block names wire tokens (the upload header and the ticket prefixes) in the spelling that the server
    still reads and writes, so a check that keeps a former name out of a listing reads the prose around the block.
    """
    lines = markdown.splitlines(keepends=True)
    for token in sorted((t for t in MarkdownIt().parse(markdown)
                         if t.type == "fence" and t.info.strip() == BLOCK_INFO and t.map),
                        key=lambda t: t.map[0], reverse=True):
        del lines[token.map[0]:token.map[1]]
    return "".join(lines)


def digest(markdown: str) -> str:
    """The SHA-256 that the run command checks: the block's normal form, as the run command hashes it."""
    return hashlib.sha256(block(markdown).encode("utf-8")).hexdigest()


def holds_block(markdown: str) -> bool:
    """Whether the text holds the block's fence: true of `upload-block.md` and of no other shipped file."""
    return BLOCK_INFO in markdown and any(
        token.type == "fence" and token.info.strip() == BLOCK_INFO for token in MarkdownIt().parse(markdown))


def fill(markdown: str) -> str:
    """Fill the constants and the digest of the reference that holds the block; any other text is returned as it is.

    A shipped file with no block is left alone, so a stray `@@` in any other file never stops a build.
    """
    if "@@" not in markdown or not holds_block(markdown):
        return markdown
    for name, value in constants().items():
        if not value or _UNSAFE & set(value):
            raise RuntimeError(f"the upload block constant {name} cannot sit inside single quotes")
        markdown = markdown.replace(f"@@{name}@@", value)
    if DIGEST_PLACEHOLDER in markdown:
        sha256 = digest(markdown)
        markdown = markdown.replace(DIGEST_PLACEHOLDER, sha256).replace(NAME_PLACEHOLDER, sha256[:NAME_CHARS])
    if "@@" in markdown:
        raise RuntimeError("the upload block holds a placeholder that no constant fills")
    return markdown


#: The reference's file name; every shipped copy of the block lives in a file of this name, or beside one in `SCRIPT_NAME`.
REFERENCE_NAME = "upload-block.md"
#: Where the Claude directory edition ships the block, relative to the skill: a file that the agent runs in place.
SCRIPT_NAME = "scripts/upload-block.sh"
_COPIED = "The skill copies this text to a private file and runs it as"
_COPIED_RUN = "T='TICKET' sh -c \"$s\" evermatter 'URL' 'FILE' ['LANE' ['NAME']]"


def script(markdown: str) -> str:
    """The block as a script file: the same code, with a comment that says how the file is run."""
    text = block(markdown)
    for old, new in ((_COPIED, "The skill runs this file as"),
                     (_COPIED_RUN, "T='TICKET' sh scripts/upload-block.sh 'URL' 'FILE' ['LANE' ['NAME']]")):
        if text.count(old) != 1:
            raise RuntimeError(f"the upload block no longer says {old!r}, which its script form replaces")
        text = text.replace(old, new)
    return text


def stale_copies(root: Path, built: str) -> list[str]:
    """Each copy of the reference under `root` whose block differs from `built`, as a path relative to `root`.

    `built` is the filled reference of this build. A copy that holds no block, or two, is stale too, unless the skill
    ships the block as a script file: then that file is the copy.
    """
    expected = block(built)
    expected_script = script(built)
    stale = []
    for path in sorted(Path(root).rglob(REFERENCE_NAME)):
        packaged = path.parent.parent / SCRIPT_NAME
        if packaged.is_file():
            if packaged.read_bytes() != expected_script.encode("utf-8"):
                stale.append(packaged.relative_to(root).as_posix())
            continue
        try:
            current = block(path.read_text(encoding="utf-8"))
        except (RuntimeError, UnicodeDecodeError):
            current = None
        if current != expected:
            stale.append(path.relative_to(root).as_posix())
    return stale

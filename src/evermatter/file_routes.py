"""How a file is kept by an app that cannot send it, said once for upload replies, `read_instructions` and the plugin.

Sending a file from a disk takes a shell and the upload block of the packaged skill. An app that has only the
connector has neither, and it looked for the block until it gave up. So every text that names the block also says what
such an app does instead. These texts name calls and links, never a command.
"""

from __future__ import annotations

from . import upload_page

#: What the person does on their Home page, for a sentence that ends with what they pick.
ON_HOME = 'signed-in Home page, where they choose "Add files", or "Add", and pick'
#: When a file that the person added on Home counts as kept.
WHEN_FILED = "kept only when the filing reads `done`"

_WHO = "No shell, no network or no Evermatter skill here?"
#: Every text that names a way on says this, or an agent takes the person's refusal for a missing shell.
_REFUSED = "If the client or person refused the send, send it no other way: say at most how they can add it."
#: The same beside a send step that describes the request: an app that can make that request sends
#: the file, so this step is not for it.
_WHO_DESCRIBED = ("Only if this app can send with neither the skill nor its own web request, and no person or rule refused "
                  "the send.")
_REFUSED_DESCRIBED = "After a refusal, say at most how to add it."
_HOLDS = "A file this app holds, like an attachment: pass it in `files`."


def _cannot(described: bool) -> str:
    who, refused = (_WHO_DESCRIBED, _REFUSED_DESCRIBED) if described else (_WHO, _REFUSED)
    return f"{who} Then do not look for a sender. {refused}"


def status_read() -> str:
    """The read of an upload's status, as the tool list of this call's app names it."""
    from . import capabilities

    return ("inspect_memory operation `uploads.status`" if capabilities.has_doors()
            else "check_progress of `upload`")


#: The save that takes a text file's words in the call itself, for each lane that keeps one file.
_AS_TEXT = {"source": "`content` of save_source, with a title",
            "evidence": "`text` of save_evidence, its name in `name`"}
#: The save that opens a link for a file that only the person can reach, for the same lanes.
_LINK_CALL = {"source": "save_source with an empty `upload`", "evidence": "save_evidence with an empty `upload`"}
_KEPT_AS = {"source": "a Source", "evidence": "Evidence"}
_ON_THE_PAGE = "They open it on the device that holds the file and pick the file there."
_MEANING = " Save what the picture means now, as capture allows."
#: The names that a reader of a reply asks `read_instructions` about, in the spelling that `asks_about_sending` compares.
_TOPICS = ("upload-block", "send-a-file")


def home_url() -> str:
    """The person's Home page on Evermatter Cloud: at the origin that the gateway names, else the usual address."""
    from . import cloud_address, command_surface

    origin = command_surface.gateway_app_origin()
    return f"{origin}/home" if origin is not None else cloud_address.HOME_URL


def no_send_step(lane: str, *, home: str | None, picture: bool = False, too_large: bool = False,
                 described: bool = False) -> dict:
    """The step after the send step, for an app with no shell or no skill: what to say, and what keeps the file.

    `home` is the person's Home page, or None where a save with an empty `upload` gives the person a link. `too_large`
    is a file that goes in parts, which no link takes. `described` says that the send step names the topic which
    describes the request, so an app without the skill can send the file itself.
    """
    meaning = _MEANING if picture else ""
    if lane not in _AS_TEXT:
        return {"step": "no_send", "text": (
            f"{_WHO} Then this app cannot send the archive, so do not look for a sender. {_REFUSED} "
            "Say that nothing is imported yet. What works: the person imports the folder on the computer that runs "
            "this memory, with Evermatter's own import, or you save single files by their handle or as text.")}
    as_text = f"A text file you read: pass it whole in {_AS_TEXT[lane]}."
    if home is not None:
        proof = " Home files it as a Source, not as proof." if lane == "evidence" else ""
        other = "It is too large for a link:" if too_large else "Else"
        return {"step": "no_send", "home_url": home, "text": (
            f"{_cannot(described)} {_HOLDS} {as_text} "
            f"{other} say it is not kept yet and give the person `home_url`, their {ON_HOME} it.{proof} "
            f"Per observe_transfer it is {WHEN_FILED}.{meaning}")}
    last = ("It is too large for a link: only an app with a shell and the Evermatter skill sends it." if too_large
            else f"Else {_LINK_CALL[lane]} gives a `page` link, where the person sends it.")
    return {"step": "no_send", "text": (
        f"{_cannot(described)} Say that this app cannot send the file, so it is not kept. {_HOLDS} {as_text} "
        f"{last}{meaning}")}


def _link_terms() -> str:
    """How long a link works and how often, as the contract of its page says."""
    return f"It takes one file, for {upload_page.SEND_SECONDS // 60} minutes."


def page_step(lane: str = "evidence", *, picture: bool = False, from_path: bool = True) -> dict:
    """The same step for an upload that has a link for the person.

    Without `from_path` the link is the only way to send: no send step stands before this one. Else the send step
    describes the request.
    """
    meaning = _MEANING if picture else ""
    text_file = f" A text file you read: pass it whole in {_AS_TEXT[lane]}." if from_path else ""
    return {"step": "page", "text": (
        f"{_cannot(True) if from_path else _REFUSED} {_HOLDS}{text_file} Else say it is not kept yet and give the person the "
        f"`page` link, for the device that has the file. {_link_terms()} The file is kept as {_KEPT_AS[lane]} only when "
        f"the `status` step reads `saved`.{meaning}")}


def batch_page_step(*, described: bool) -> dict:
    """The page step for a batch, whose tickets hold one page each."""
    return {"step": "page", "text": (
        f"{_cannot(described)} Say that the files are not kept yet and give the person the `page` link of each ticket "
        f"in `tickets`. {_ON_THE_PAGE} Each link takes one file. A ticket without a `page` is for a file that is too large "
        "for a link: only the upload block sends it. Each file is kept as Evidence only when the `status` step reads "
        "`saved` for it.")}


def asks_about_sending(topic: str) -> bool:
    """Whether a `read_instructions` topic asks for the upload block, as a reply names it, or how to send a file."""
    name = "-".join(topic.casefold().replace("-", " ").split())
    return name in _TOPICS  # nosemgrep: ep-lexical-intent -- two topic names of this server, not a person's words.


def guide(*, home: str | None) -> dict:
    """What `read_instructions` answers for the upload block: where it is, and each way to keep a file without it."""
    if home is not None:
        other = (f"say that it is not kept yet and give the person `home_url`, their {ON_HOME} the file. Then follow "
                 f"observe_transfer: the file is {WHEN_FILED}.")
    else:
        other = (f"call {_LINK_CALL['source']}, or {_LINK_CALL['evidence']} for proof. Say that the file is not kept "
                 f"yet and give the person the reply's `page` link. {_ON_THE_PAGE} The file is kept only when the "
                 "reply's `status` step reads `saved`. If the server gives no such link, say that this app cannot keep "
                 "the file.")
    return {
        "topic": "upload-block",
        **({"home_url": home} if home is not None else {}),
        "guide": (
            "The upload block sends a file from a disk. It is part of the packaged Evermatter skill, and no server "
            "reply carries it. With a shell and that skill, load the skill and read its upload-block reference. With "
            "the connector alone, do not look for it. Take the first of these that fits, "
            "but not for a send that the client or the person refused: that file stays unsent, and you say at most how the "
            "person can add it. "
            "1. This app holds a file handle, such as an attachment of this chat: pass it in `files` of save_source, or "
            "of save_evidence for proof. "
            f"2. A text file that you have read: pass the whole text unchanged in {_AS_TEXT['source']}, or in "
            f"{_AS_TEXT['evidence']}. "
            "3. Any other file, where no Evermatter skill is installed and this app can send a file in a web request of its "
            f"own: ask for its upload, and topic `uploads.request` describes that request. 4. Else: {other}"),
    }

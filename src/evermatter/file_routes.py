"""How a file is kept by an app that cannot send it, said once for upload replies, `read_instructions` and the plugin.

Sending a file from a disk takes a shell and the upload block of the packaged skill. An app that has only the
connector has neither, and it looked for the block until it gave up. So every text that names the block also says what
such an app does instead. These texts name calls and links, never a command.
"""

from __future__ import annotations

#: What the person does on their Home page, for a sentence that ends with what they pick.
ON_HOME = 'signed-in Home page, where they choose "Add files", or "Add", and pick'
#: When a file that the person added on Home counts as kept.
WHEN_FILED = "kept only when the filing reads `done`"

_WHO = "No shell, no network or no Evermatter skill here?"
_REFUSED = "A send that the client or the person refused is not this case."
#: The same beside a send step that describes the request: an app with a shell or the web can send the file, so this
#: step is not for it.
_WHO_DESCRIBED = "Can this app send the file neither with the Evermatter skill nor with a request of its own to the web?"


def _cannot(described: bool) -> str:
    return f"{_WHO_DESCRIBED if described else _WHO} Then do not look for a sender. {_REFUSED}"


def status_read() -> str:
    """The read of an upload's status, as the tool list of this call's app names it."""
    from . import capabilities

    return ("inspect_memory operation `uploads.status`" if capabilities.has_doors()
            else "check_progress of `upload`")


#: The save that takes a text file's words in the call itself, for each lane that keeps one file.
_AS_TEXT = {"source": "`content` of save_source, with a title",
            "evidence": "`text` of save_evidence, with the file name in `name`"}
_PAGE_CALL = "upload_files with lane `evidence`, `scope` and `category`"
_ON_THE_PAGE = "They open it on the device that holds the file and pick the file there."
#: The names that a reader of a reply asks `read_instructions` about, in the spelling that `asks_about_sending` compares.
_TOPICS = ("upload-block", "send-a-file")


def home_url() -> str:
    """The person's Home page on Evermatter Cloud: at the origin that the gateway names, else the usual address."""
    from . import cloud_address, command_surface

    origin = command_surface.gateway_app_origin()
    return f"{origin}/home" if origin is not None else cloud_address.HOME_URL


def no_send_step(lane: str, *, home: str | None, page_call: bool = True, picture: bool = False,
                 described: bool = False) -> dict:
    """The step after the send step, for an app with no shell or no skill: what to say, and what keeps the file.

    `home` is the person's Home page, or None on a server that has none. `page_call` is false for a file that is too
    large for the page of a personal server. `described` says that the send step names the topic which describes the
    request, so an app without the skill can send the file itself.
    """
    meaning = " Save what the picture means now, as capture allows." if picture else ""
    if lane not in _AS_TEXT:
        return {"step": "no_send", "text": (
            f"{_WHO} Then this app cannot send the archive, so do not look for a sender. {_REFUSED} "
            "Say that nothing is imported yet. What works: the person imports the folder on the computer that runs "
            "this memory, with Evermatter's own import, or you save single files by their handle or as text.")}
    as_text = f"the whole text unchanged in {_AS_TEXT[lane]}"
    if home is not None:
        proof = " Home keeps it as a Source, not as proof." if lane == "evidence" else ""
        return {"step": "no_send", "home_url": home, "text": (
            f"{_cannot(described)} A file that this app holds: pass it in `files`. A text file you have read: pass {as_text}. "
            f"Any other file: say it is not kept yet and give the person `home_url`, their {ON_HOME} the file.{proof} "
            f"Follow observe_transfer: it is {WHEN_FILED}.{meaning}")}
    # That page files Evidence only, so an app that asked for a Source must tell the person what the file becomes.
    as_proof = ", kept as proof, not as a Source" if lane == "source" else ""
    from_a_device = f"; or {_PAGE_CALL}, whose `page` link lets the person send the file{as_proof}" if page_call else ""
    return {"step": "no_send", "text": (
        f"{_cannot(described)} Say that this app cannot send the file, so it is not kept. What works: a file handle that this app holds, in `files`; for a "
        f"text file that you have read, {as_text}{from_a_device}.{meaning}")}


def page_step() -> dict:
    """The same step for a ticket of a personal server that has a page to send the file from. Its send step describes
    the request."""
    return {"step": "page", "text": (
        f"{_WHO_DESCRIBED} Say that the file is not kept yet and give the person this reply's `page` link. {_ON_THE_PAGE} The "
        "link works once, for this upload's lifetime. The file is kept as Evidence only when the `status` step reads "
        "`saved`.")}


def batch_no_send_step(step: dict) -> dict:
    """A single ticket's step for the whole batch, whose send step describes no request."""
    return {**step, "text": step["text"].replace(_WHO_DESCRIBED, _WHO)}


def batch_page_step() -> dict:
    """The page step for a batch, whose tickets hold one page each."""
    return {"step": "page", "text": (
        f"{_WHO} Say that the files are not kept yet and give the person the `page` link of each ticket in `tickets`. "
        f"{_ON_THE_PAGE} Each link works once. A ticket without a `page` is for a file that is too large for it. Each "
        f"file is kept as Evidence only when {status_read()}, with that ticket's `status`, "
        "reads `saved`.")}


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
        other = (f"call {_PAGE_CALL}. Say that the file is not kept yet and give the person the reply's `page` link. "
                 f"{_ON_THE_PAGE} The file is kept as proof, and only when the reply's `status` step reads `saved`. If "
                 "the server gives no such link, say that this app cannot keep the file.")
    return {
        "topic": "upload-block",
        **({"home_url": home} if home is not None else {}),
        "guide": (
            "The upload block sends a file from a disk. It is part of the packaged Evermatter skill, and no server "
            "reply carries it. With a shell and that skill, load the skill and read its upload-block reference. With "
            "the connector alone, do not look for it. Take the first of these that fits, "
            "but not for a send that the client or the person refused: that file stays unsent. "
            "1. This app holds a file handle: pass it in `files` of save_source, or of save_evidence for proof. "
            f"2. A text file that you have read: pass the whole text unchanged in {_AS_TEXT['source']}, or in "
            f"{_AS_TEXT['evidence']}. "
            "3. Any other file, where you can reach the web: ask for its upload, and topic `uploads.request` describes the "
            f"request that sends it. 4. Else: {other}"),
    }

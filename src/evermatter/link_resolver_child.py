"""The child of the `media-text` route: one read of one video's own site, in a process of its own.

`media_text` starts it as `python -I -m evermatter.link_resolver_child OUTPUT` and writes one JSON request to its input.
The request holds the checked item ID and its canonical address, the extractor's name, the step and
its limits, and nothing else from the caller. The child writes one JSON answer to OUTPUT and exits. The site's words
reach the answer only as data; the parent checks their size and shape before it uses any of them.

yt-dlp loads inside a step, never at import, so the caption choice below runs and tests without it, and a service
that lacks the `link` extra imports this module without error.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlsplit

from . import link_values

#: The two reads of one video, its details and captions, then its comments; and one listing of a site's videos or channels.
STEPS = ("text", "comments", "search")  # nosemgrep: ep-word-set -- the closed set of this protocol's steps, not vocabulary.
#: The order a comments read follows: the site's own order of importance, or the newest first.
TOP, NEW = "top", "new"
COMMENT_ORDERS = (TOP, NEW)
#: The listings a `search` step reads, each with the slots that its address holds.
# nosemgrep: ep-word-dict -- the closed set of this protocol's page kinds, not vocabulary.
PAGE_SLOTS = {"videos": ("query",), "channels": ("query",), "uploads": ("channel",), "channel_videos": ("query", "channel")}
MAX_QUERY_CHARS = 200
MAX_LISTED = 50
#: The form of a channel id in an address. The parent checks the row's own shape first.
_CHANNEL_FORM = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
#: What an error answer names. The parent adds `timeout` and `stopped`, which only it can see.
# nosemgrep: ep-word-set -- the closed set of this protocol's failure causes, not vocabulary.
CAUSES = ("rate_limited", "server_error", "no_network", "extractor", "not_installed", "malformed")
#: Whose words a caption track holds: the uploader's own, or the site's automatic captions.
UPLOADER, AUTOMATIC = "uploader", "automatic"
#: How the track's language relates to the video's: the same, another one, or a video whose language no rule settles.
VIDEO_LANGUAGE, OTHER_LANGUAGE, LANGUAGE_UNKNOWN = "video-language", "other-language", "language-unknown"
#: yt-dlp's `language_preference` for the audio the site marks as the original recording (its ORIGINAL_LANG_VALUE).
_ORIGINAL_AUDIO = 10
#: The site's own name for the live chat replay among a video's subtitles. It holds viewers' messages, not captions.
_LIVE_CHAT = "live_chat"
#: yt-dlp marks the automatic track of the video's original language with this key suffix.
_ORIGINAL_SUFFIX = "-orig"
#: The shape of a language code (BCP 47: a language, then subtags). It checks form, not meaning.
_LANGUAGE_SHAPE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$")
#: An address space of 4 GiB covers the resolver and its HTTP stack; a hostile page cannot ask for more.
_MEMORY_BYTES = 4 * 1024**3
#: Room above the answer's own bound for the caption file the child writes before it answers.
_FILE_SLACK_BYTES = 1024**2
_MAX_REQUEST_BYTES = 64 * 1024
_MAX_DIAGNOSTIC_CHARS = 300
_RETRIES = 3
_SOCKET_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class Choice:
    """The caption track to read, and what the header of the saved document says about it."""

    kind: str
    language: str | None
    match: str
    track: Mapping[str, Any]


class ChildError(Exception):
    """A failure with a closed `cause`; `message` goes to the diagnostics only."""

    def __init__(self, cause: str, message: str = "") -> None:
        super().__init__(message or cause)
        self.cause = cause
        self.message = message or cause


# --- the caption choice: pure, no yt-dlp ---------------------------------------------------------------------------


def language_code(value: object) -> str | None:
    """A language code in one form (lower case, hyphens, no original-track suffix), or None for anything else."""
    if not isinstance(value, str):
        return None
    code = value.strip().lower().replace("_", "-")
    code = code.removesuffix(_ORIGINAL_SUFFIX)
    return code if _LANGUAGE_SHAPE.match(code) else None


def _same_language(left: str, right: str) -> bool:
    return left == right or left.split("-")[0] == right.split("-")[0]


def _vtt_track(tracks: object) -> Mapping[str, Any] | None:
    if not isinstance(tracks, list):
        return None
    return next(
        (t for t in tracks if isinstance(t, Mapping) and t.get("ext") == "vtt" and isinstance(t.get("url"), str)), None
    )


def _readable(tracks: object, *, drop: str | None = None) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """The tracks that carry WebVTT, by language code: `{code: (the site's key, the track)}`, first key per code."""
    found: dict[str, tuple[str, Mapping[str, Any]]] = {}
    if not isinstance(tracks, Mapping):
        return found
    for key, formats in tracks.items():
        code = language_code(key)
        track = _vtt_track(formats)
        if key == drop or code is None or track is None:
            continue
        found.setdefault(code, (str(key), track))
    return found


def _original_automatic(tracks: object) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """The automatic tracks of the video's own language. A plain key is a translation unless its address names none."""
    found: dict[str, tuple[str, Mapping[str, Any]]] = {}
    if not isinstance(tracks, Mapping):
        return found
    for key, formats in tracks.items():
        code = language_code(key)
        track = _vtt_track(formats)
        if code is None or track is None:
            continue
        original = str(key).endswith(_ORIGINAL_SUFFIX) or "tlang" not in urlsplit(str(track["url"])).query
        if original and (code not in found or str(key).endswith(_ORIGINAL_SUFFIX)):
            found[code] = (str(key), track)
    return found


def video_language(info: Mapping[str, Any], originals: Mapping[str, object]) -> str | None:
    """The language the video is spoken in, or None.

    Rule A: the audio the site marks as the original recording names its language. Rule B: the video has exactly one
    automatic track of its original language. The top-level `language` field is never read: it describes the page.
    """
    formats = info.get("formats")
    marked = {
        code
        for fmt in (formats if isinstance(formats, list) else [])
        if isinstance(fmt, Mapping)
        and fmt.get("acodec") != "none"
        and fmt.get("language_preference") == _ORIGINAL_AUDIO
        and (code := language_code(fmt.get("language")))
    }
    if len(marked) == 1:
        return next(iter(marked))
    if len(originals) == 1:
        return next(iter(originals))
    return None


def _pick(tracks: Mapping[str, tuple[str, Mapping[str, Any]]], language: str) -> tuple[str, Mapping[str, Any]] | None:
    """The track whose whole code is `language`, else the first one that shares its primary subtag."""
    if language in tracks:
        return language, tracks[language][1]
    return next(((code, found[1]) for code, found in tracks.items() if _same_language(code, language)), None)


def choose_captions(info: Mapping[str, Any]) -> Choice | None:
    """The one caption track to save, from the caption formats only, or None.

    In order: the uploader's track in the video's language; the automatic track of the original language; any other
    uploader's track. A video whose language no rule settles gets the uploader's first track, marked as such, and
    never an automatic one. The site is never asked to translate.
    """
    uploader = _readable(info.get("subtitles"), drop=_LIVE_CHAT)
    originals = _original_automatic(info.get("automatic_captions"))
    language = video_language(info, originals)
    if language is None:
        if uploader:
            code, (_, track) = next(iter(uploader.items()))
            return Choice(UPLOADER, code, LANGUAGE_UNKNOWN, track)
        return None
    if (hit := _pick(uploader, language)) is not None:
        return Choice(UPLOADER, hit[0], VIDEO_LANGUAGE, hit[1])
    if (hit := _pick(originals, language)) is not None:
        return Choice(AUTOMATIC, hit[0], VIDEO_LANGUAGE, hit[1])
    if uploader:
        code, (_, track) = next(iter(uploader.items()))
        return Choice(UPLOADER, code, OTHER_LANGUAGE, track)
    return None


def on_hosts(address: str, hosts: list[str]) -> bool:
    """True when `address` is an https address on one of `hosts` or their subdomains."""
    try:
        parts = urlsplit(address)
    except ValueError:  # its message quotes the address, which can hold a person's words
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and "\\" not in address and any(host == h or host.endswith("." + h) for h in hosts)


def scrub(message: str) -> str:
    """A diagnostic line with a bound and with every address, path and parameter removed: an extractor message can embed signed ones."""
    words = ["<address>" if any(mark in word for mark in "/\\=") else word for word in str(message).split()]
    text = "".join(c if c.isprintable() else " " for c in " ".join(words))
    return text[:_MAX_DIAGNOSTIC_CHARS]


# --- the request ---------------------------------------------------------------------------------------------------


def _count(value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ChildError("malformed", "a limit in the request is missing or out of range")
    return value


def parse_request(raw: bytes) -> dict[str, Any]:
    """The request, or ChildError: the child trusts nothing the caller sent beyond these checked fields."""
    try:
        request = json.loads(raw)
    except ValueError:
        raise ChildError("malformed", "the request is not JSON") from None
    if not isinstance(request, dict) or request.get("step") not in STEPS:
        raise ChildError("malformed", "the request names no known step")
    hosts = request.get("hosts")
    extractor = request.get("extractor")
    address = request.get("address")
    item_id = request.get("item_id")
    search = request["step"] == "search"
    if not (isinstance(hosts, list) and 0 < len(hosts) <= 16 and all(isinstance(h, str) and h for h in hosts)):
        raise ChildError("malformed", "the request names no hosts")
    if not (isinstance(extractor, str) and extractor.isascii() and extractor.isalnum()):
        raise ChildError("malformed", "the request names no extractor")
    if not (isinstance(address, str) and on_hosts(address, hosts)):
        raise ChildError("malformed", "the request address is not an https address on its hosts")
    if search:
        return _parse_search(request, hosts, extractor, address)
    if not isinstance(item_id, str) or not item_id:
        raise ChildError("malformed", "the request has no checked item id")
    checked = {"step": request["step"], "hosts": hosts, "extractor": extractor, "address": address,
               "item_id": item_id, "max_bytes": _count(request.get("max_bytes"), 1024, 1 << 31)}
    if request["step"] == "comments":
        checked["max_comments"] = _count(request.get("max_comments"), 1, 100_000)
        checked["max_replies"] = _count(request.get("max_replies"), 0, 1_000)
        checked["comment_sort"] = request.get("comment_sort", TOP)
        if checked["comment_sort"] not in COMMENT_ORDERS:
            raise ChildError("malformed", "the request names no known order of comments")
    return checked


def _parse_search(request: Mapping[str, Any], hosts: list[str], extractor: str, template: str) -> dict[str, Any]:
    """The checked request of a listing. Its address is the row's template; this fills the slots with checked values."""
    kind, query, channel = request.get("kind"), request.get("query"), request.get("channel")
    slots = PAGE_SLOTS.get(kind) if isinstance(kind, str) else None
    if slots is None:
        raise ChildError("malformed", "the request names no known page kind")
    values: dict[str, str] = {}
    if "query" in slots:
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
            raise ChildError("malformed", "the query is empty or over its length")
        values["query"] = quote_plus(query)
    if "channel" in slots:
        if not isinstance(channel, str) or not _CHANNEL_FORM.fullmatch(channel):
            raise ChildError("malformed", "the channel id has the wrong form")
        values["channel"] = channel
    address = template
    for slot, value in values.items():
        address = address.replace("{" + slot + "}", value)
    return {"step": "search", "kind": kind, "hosts": hosts, "extractor": extractor, "address": address,
            "limit": _count(request.get("limit"), 1, MAX_LISTED), "query": query if "query" in slots else None,
            "max_bytes": _count(request.get("max_bytes"), 1024, 1 << 31)}


# --- the three steps: yt-dlp loads here -------------------------------------------------------------------------------


def _options(request: Mapping[str, Any]) -> dict[str, Any]:
    """The downloader's options: one extractor, no plugin, JavaScript runtime, cache or configuration, no streams."""
    name = request["extractor"].lower()
    arguments: dict[str, list[str]] = {"skip": ["hls", "dash", "translated_subs"]}
    options: dict[str, Any] = {
        "allowed_extractors": [f"^{re.escape(name)}$"],
        "js_runtimes": {},
        "noplaylist": True,
        "ignore_no_formats_error": True,
        "retries": _RETRIES,
        "extractor_retries": _RETRIES,
        "fragment_retries": _RETRIES,
        "file_access_retries": 0,
        "socket_timeout": _SOCKET_TIMEOUT_SECONDS,
        "color": "never",
    }
    if request["step"] == "comments":
        options["getcomments"] = True
        arguments["comment_sort"] = [request["comment_sort"]]
        arguments["max_comments"] = [str(request["max_comments"]), "all", "all", str(request["max_replies"]), "all"]
    options["extractor_args"] = {name: arguments}
    return options


def _load_resolver():
    try:
        from . import link_resolver
    except ImportError:
        raise ChildError("not_installed", "yt-dlp is not installed") from None
    return link_resolver


def _chain(error: BaseException) -> Iterator[BaseException]:
    """The error and what raised it, however yt-dlp links them: `__cause__`, `__context__`, `cause` and `exc_info`."""
    seen: set[int] = set()
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        exc_info = getattr(current, "exc_info", None)
        pending += [
            current.__cause__, current.__context__, getattr(current, "cause", None),
            exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) == 3 else None,
        ]


def classify(error: BaseException) -> str:
    """The closed cause of a failure: the site's own refusal to answer now, its failure, a dead network, or any other."""
    try:
        from yt_dlp.networking.exceptions import HTTPError, TransportError
    except ImportError:
        return "extractor"
    for link in _chain(error):
        if isinstance(link, HTTPError):
            if link.status == 429:
                return "rate_limited"
            if link.status >= 500:
                return "server_error"
        elif isinstance(link, TransportError):
            return "no_network"
    return "extractor"


def _outline(error: BaseException) -> str:
    """The types of a failure and the site's HTTP status, without its words: a library can quote part of a proxy's login."""
    status = next((link.status for link in _chain(error) if isinstance(getattr(link, "status", None), int)), None)
    return type(error).__name__ + (f": HTTP {status}" if status is not None else "")


def _chapters(info: Mapping[str, Any]) -> list[dict[str, Any]]:
    listed = info.get("chapters")
    chapters = []
    for chapter in listed if isinstance(listed, list) else []:
        if not isinstance(chapter, Mapping):
            continue
        start = link_values.seconds(chapter.get("start_time"))
        title = link_values.line(chapter.get("title"), link_values.MAX_CHAPTER_CHARS)
        if start is not None and title is not None:
            chapters.append({"start": start, "title": title})
    return chapters[:link_values.MAX_CHAPTERS]


def _details(info: Mapping[str, Any], resolver) -> dict[str, Any]:
    """The video's details as plain values; each is checked again by the parent."""
    stated = info.get("comment_count")
    description = info.get("description")
    return {
        "title": link_values.line(info.get("title")),
        "uploader": link_values.line(info.get("uploader") or info.get("channel")),
        "published": resolver.published_date(dict(info), []),
        "description": description if isinstance(description, str) and description.strip() else None,
        "duration": link_values.seconds(info.get("duration")),
        "availability": link_values.line(info.get("availability")),
        "chapters": _chapters(info),
        "comment_count": stated if isinstance(stated, int) and not isinstance(stated, bool) and stated >= 0 else None,
    }


def _download_captions(request: Mapping[str, Any], info: Mapping[str, Any], choice: Choice, scratch: Path, resolver) -> str | None:
    """The track as timed lines, or None when the track holds no text."""
    track = dict(choice.track)
    if not on_hosts(track["url"], request["hosts"]):
        raise ChildError("extractor", "the caption address is not on the video's own site")
    headers = track.pop("http_headers", info.get("http_headers"))
    if isinstance(headers, Mapping):
        track["http_headers"] = {
            key: value for key, value in headers.items() if isinstance(key, str) and key.lower() != "cookie"
        }
    track.pop("cookies", None)
    path = scratch / "captions.vtt"
    downloader = resolver.new_downloader(
        {"allowed_extractors": ["^none$"], "js_runtimes": {}, "nopart": True, "overwrites": True,
         "retries": _RETRIES, "socket_timeout": _SOCKET_TIMEOUT_SECONDS, "continuedl": False, "color": "never"},
        None, cookieless=True,
    )
    downloader.dl(str(path), track, subtitle=True)
    lines, _reason = resolver.transcript_from_bytes(path.read_bytes(), max_chars=None)
    return lines


def _text_step(request: Mapping[str, Any], scratch: Path) -> dict[str, Any]:
    resolver = _load_resolver()
    refusals: list[bool] = []
    info = resolver.resolve(
        request["address"], request["extractor"], None, options=_options(request), expected_id=request["item_id"],
        on_refusal=lambda: refusals.append(True),
    )
    choice = choose_captions(info)
    lines = _download_captions(request, info, choice, scratch, resolver) if choice is not None else None
    captions = None
    if choice is not None and lines is not None:
        captions = {"kind": choice.kind, "language": choice.language, "match": choice.match, "text": lines}
    return {"ok": True, "step": "text", "details": _details(info, resolver), "captions": captions, "withheld": bool(refusals)}


#: What a listing's entry may carry to the parent. An address is never among them: the parent builds each link itself.
# nosemgrep: ep-word-set -- the closed set of this protocol's entry keys, not vocabulary.
_ENTRY_KEYS = ("id", "title", "channel", "channel_id", "uploader_id", "duration", "view_count", "concurrent_view_count",
               "live_status", "timestamp", "channel_follower_count")


def _plain(entry: Mapping[str, Any]) -> dict[str, Any]:
    return {key: entry[key] for key in _ENTRY_KEYS if isinstance(entry.get(key), str | int | float)}


def _search_step(request: Mapping[str, Any]) -> dict[str, Any]:
    resolver = _load_resolver()
    options = {
        "js_runtimes": {}, "retries": _RETRIES, "extractor_retries": _RETRIES, "file_access_retries": 0,
        "socket_timeout": _SOCKET_TIMEOUT_SECONDS, "color": "never",
        # The site gives only an age such as "2 years ago" in a listing; this turns it into an approximate time.
        "extractor_args": {"youtubetab": {"approximate_date": [""]}},
    }
    page, entries = resolver.listing(request["address"], request["extractor"], options, request["limit"])
    # A search page names itself by the query, which stays off the disk; the maker's statements are all that is asked of it.
    statements = {key: value for key, value in _plain(page).items() if key not in ("id", "title")}
    return {"ok": True, "step": "search", "page": statements, "entries": [_plain(e) for e in entries if isinstance(e, Mapping)]}


def _comments_step(request: Mapping[str, Any]) -> dict[str, Any]:
    from . import link_discussion

    resolver = _load_resolver()
    info = resolver.resolve(
        request["address"], request["extractor"], None, options=_options(request), expected_id=request["item_id"],
    )
    availability = info.get("availability")
    if not isinstance(availability, str) or len(availability) > link_values.MAX_LINE_CHARS:
        availability = None
    later = info.get("__post_extractor")
    read = later() if callable(later) else {}
    listed = read.get("comments") if isinstance(read, Mapping) else None
    comments = [
        {key: comment[key] for key in link_discussion.SOURCE_KEYS if key in comment}
        for comment in (listed if isinstance(listed, list) else [])
        if isinstance(comment, Mapping)
    ][: request["max_comments"] * 2]
    return {"ok": True, "step": "comments", "comments": comments, "availability": availability}


# --- the process -----------------------------------------------------------------------------------------------------


def _limit_resources(answer_bytes: int) -> None:
    """Bound this process's memory and the files it can write before any step runs. A system without them runs unbounded."""
    try:
        import resource
    except ImportError:
        return
    for name, cap in (("RLIMIT_AS", _MEMORY_BYTES), ("RLIMIT_FSIZE", answer_bytes + _FILE_SLACK_BYTES), ("RLIMIT_CORE", 0)):
        kind = getattr(resource, name, None)
        if kind is None:
            continue
        soft, hard = resource.getrlimit(kind)
        limit = min(value for value in (soft, hard, cap) if value != resource.RLIM_INFINITY)
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(kind, (limit, limit))


def _failure(cause: str, message: str) -> dict[str, Any]:
    return {"ok": False, "cause": cause, "message": scrub(message)}


def _answer(request: Mapping[str, Any], scratch: Path) -> dict[str, Any]:
    try:
        if request["step"] == "search":
            return _search_step(request)
        return _text_step(request, scratch) if request["step"] == "text" else _comments_step(request)
    except ChildError as error:
        return _failure(error.cause, error.message)
    except Exception as error:  # noqa: BLE001 - the resolver fails with its own types; each is classified, none escapes
        if type(error).__name__ == "LinkSaveError":
            return _failure("extractor", f"LinkSaveError: {error}")
        return _failure(classify(error), _outline(error))


def _write(output: Path, answer: Mapping[str, Any], max_bytes: int) -> None:
    # A site can send half of a surrogate pair, which no UTF-8 file holds: it becomes a question mark.
    data = json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
    if len(data) > max_bytes:
        data = json.dumps(_failure("malformed", "the answer was over its size limit")).encode("utf-8")
    partial = output.with_name(output.name + ".partial")
    partial.write_bytes(data)
    os.replace(partial, output)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        return 2
    output = Path(args[0])
    try:
        request = parse_request(sys.stdin.buffer.read(_MAX_REQUEST_BYTES))
    except ChildError as error:
        _write(output, _failure(error.cause, error.message), 4096)
        return 0
    _limit_resources(request["max_bytes"])
    _write(output, _answer(request, output.parent), request["max_bytes"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The yt-dlp code that two callers share: `evermatter save` on the person's device, and the `media-text` child.

Only those two import this module, because it imports yt-dlp at load. The serving process never does: it starts
`link_resolver_child` in its own process (`media_text`). A resolver's own message can embed a signed address or a login,
so it is never printed, logged or stored as it came: the child passes on this module's codes, an error's type and its
HTTP status.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import itertools
import re
from collections.abc import Callable
from functools import cached_property
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any

import yt_dlp
from yt_dlp import webvtt
from yt_dlp.cookies import SUPPORTED_BROWSERS, YoutubeDLCookieJar
from yt_dlp.utils import clean_html

from . import semantic_segments
from .link_values import line, moment

RESOLVE_TIMEOUT_SECONDS = 60
_MAX_FOLLOWED_RESULTS = 3
#: yt-dlp's WebVTT parser reports cue times on the 90 kHz MPEG clock.
_CUE_CLOCK_HZ = 90_000

_FIXES = {
    "LINK_INVALID": "give one http or https link",
    "BROWSER_UNSUPPORTED": "pass --browser with one of "
    + ", ".join(sorted(SUPPORTED_BROWSERS))
    + ", optionally followed by :PROFILE",
    "COOKIES_UNREADABLE": "the browser's cookie store is locked, encrypted or missing; close the browser, or name another with --browser",
    "RESOLVE_TIMEOUT": f"the provider did not answer within {RESOLVE_TIMEOUT_SECONDS} seconds; run the command again",
    "RESOLVE_FAILED": "the provider's page could not be read; check the link, and add --browser NAME when the post needs your login",
    "OTHER_PROVIDER": "the link leads to another provider's player, which this command does not follow; save that provider's own link",
    "PLAYLIST_REFUSED": "the link is a playlist or collection; give the link of one post",
    "NO_MEDIA": "the post holds no media this command can download",
    "NO_SINGLE_FILE_FORMAT": "the post offers no single-file format, and this command cannot merge separate video and audio",
    "TOO_LARGE": "the file is over the service's upload limit; save a smaller copy with --file, or on your own server raise EVERMATTER_UPLOAD_SESSION_MAX_BYTES",
    "DOWNLOAD_TOO_SLOW": "the download stayed under 256 KiB/s; run the command again to resume it",
    "DOWNLOAD_FAILED": "the download failed; run the command again to resume it",
    "UPLOAD_FAILED": "the file did not reach the service; run the command again to resume the upload",
    "SERVICE_UNREACHABLE": "the service could not be reached; check --service and run the command again",
    "SIGN_IN_FAILED": "sign-in to the service did not finish; run the command again and approve it in the browser",
    "FILE_UNREADABLE": "--file names no regular file that you can read; check the path",
    "INFO_UNREADABLE": "--info is not a JSON object that this command can read; give the metadata file that your downloader wrote",
    "LINK_FILE_MISMATCH": "the metadata file does not belong to this link; pass the metadata file that your downloader wrote for this link, or give the post's full address as the link (a short share link names no item id)",
    "LINK_RECORD_INVALID": "the metadata holds a value that the link record refuses; correct that value in the metadata file (the record's provider_id is its `id`), or run the command without --info",
    "KIND_REQUIRED": "this link names no source kind; pass --kind with the kind that fits the file, such as a slug from your vault's source kinds",
    "OPTION_INVALID": "check the options of the command",
}


class LinkSaveError(Exception):
    """A closed outcome: `code` names the failure and the message names what to change."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or _FIXES[code])
        self.code = code
        self.message = message or _FIXES[code]


class Silent:
    """yt-dlp's logger, with nothing kept: its messages can hold signed addresses and cookie paths."""

    def debug(self, _message: str) -> None: ...
    def info(self, _message: str) -> None: ...
    def warning(self, _message: str) -> None: ...
    def error(self, _message: str) -> None: ...


class _DiscardingCookieJar(YoutubeDLCookieJar):
    def set_cookie(self, _cookie: Cookie) -> None:
        """Discard cookies that the extractor sets or the network returns."""


class _CookielessDownloader(yt_dlp.YoutubeDL):
    # The extractor can set preference cookies even when no cookie file or browser is configured.
    @cached_property
    def cookiejar(self) -> YoutubeDLCookieJar:
        return _DiscardingCookieJar()

    def build_request_director(self, handlers, preferences=None):
        # Urllib uses this jar on redirects too. Requests builds a separate jar for a redirected request.
        return super().build_request_director((handler for handler in handlers if handler.RH_KEY == "Urllib"), preferences)


def new_downloader(options: dict[str, Any], cookies: tuple | None, *, cookieless: bool = False) -> yt_dlp.YoutubeDL:
    params = {
        "logger": Silent(),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "cachedir": False,
        "updatetime": False,
        "ignoreerrors": False,
        **options,
    }
    if cookies is not None:
        params["cookiesfrombrowser"] = cookies
    ydl = (_CookielessDownloader if cookieless else yt_dlp.YoutubeDL)(params)
    if cookies is not None:
        try:
            # yt-dlp reads the browser's cookie store lazily, on the first request; read it now so a missing,
            # locked or encrypted store is reported as such, not as an unreadable page.
            ydl.cookiejar  # noqa: B018
        except Exception as error:  # noqa: BLE001 - each browser's store fails with its own error types
            raise LinkSaveError("COOKIES_UNREADABLE") from error
    return ydl


def resolve(
    url: str, extractor_key: str, cookies: tuple | None, *, options: dict[str, Any] | None = None,
    expected_id: str | None = None, on_refusal: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """The unprocessed result. A service read pins the extractor and requires a direct result for the checked item."""
    if expected_id is not None:
        ydl = new_downloader(options or {}, None, cookieless=True)
        if on_refusal is not None:
            _note_refusals(ydl.get_info_extractor(extractor_key), on_refusal)
        info = ydl.extract_info(url, download=False, process=False, ie_key=extractor_key)
        if (
            not isinstance(info, dict)
            or info.get("_type", "video") != "video"
            or info.get("entries") is not None
            or info.get("id") != expected_id
        ):
            raise LinkSaveError("RESOLVE_FAILED", "the extractor did not return the requested item")
        return info

    ydl = new_downloader(options or {}, cookies)
    info = ydl.extract_info(url, download=False, process=False)
    overlay: dict[str, Any] = {}
    for _ in range(_MAX_FOLLOWED_RESULTS):
        kind = info.get("_type", "video")
        if kind in ("playlist", "multi_video") or info.get("entries") is not None:
            raise LinkSaveError("PLAYLIST_REFUSED")
        if kind not in ("url", "url_transparent"):
            return {**info, **overlay} if overlay else info
        if info.get("ie_key") != extractor_key:
            raise LinkSaveError("OTHER_PROVIDER")
        if kind == "url_transparent":
            overlay = {
                **overlay,
                **{
                    k: v
                    for k, v in info.items()
                    if v is not None and k not in ("_type", "url", "ie_key")
                },
            }
        info = ydl.extract_info(info["url"], download=False, process=False, ie_key=extractor_key)
    raise LinkSaveError("OTHER_PROVIDER")


def _note_refusals(extractor: Any, on_refusal: Callable[[], None]) -> None:
    """Call `on_refusal` when the site withholds the item. With `ignore_no_formats_error` yt-dlp only warns there.

    Every refusal passes through `raise_no_formats`. The stream list says nothing about it, because yt-dlp adds
    preview images to that list after the refusal.
    """
    refuse = extractor.raise_no_formats

    def noted(*args: Any, **kwargs: Any) -> Any:
        on_refusal()
        return refuse(*args, **kwargs)

    extractor.raise_no_formats = noted


def listing(address: str, extractor_key: str, options: dict[str, Any], limit: int) -> tuple[dict[str, Any], list[Any]]:
    """One listing page: what it states about itself, and at most `limit` flat entries. No entry is opened."""
    extractor = yt_dlp.extractor.get_info_extractor(extractor_key)
    ydl = new_downloader(
        {**options, "allowed_extractors": [f"^{re.escape(extractor.IE_NAME.lower())}$"], "extract_flat": True}, None, cookieless=True)
    page = ydl.extract_info(address, download=False, process=False, ie_key=extractor_key)
    if not isinstance(page, dict) or page.get("_type") != "playlist":
        raise LinkSaveError("RESOLVE_FAILED", "the extractor did not return a listing")
    entries = list(itertools.islice(page.get("entries") or (), limit))
    return {key: value for key, value in page.items() if key != "entries"}, entries


#: Zero-width space and byte order mark, which styled tracks scatter through their lines. The joiners U+200C and
#: U+200D stay, because scripts and emoji need them.
_NO_WIDTH = str.maketrans("", "", "\u200b\ufeff")


def _from_first_cue(raw: bytes) -> bytes:
    """`raw` under a bare header, from its first cue on.

    YouTube writes `Style:` and CSS lines before the first cue, and yt-dlp's header reader refuses them. A WebVTT player
    skips what precedes the first cue, as this does. A file that is no WebVTT track goes on to the parser, which names that.
    """
    if not raw.lstrip(b"\xef\xbb\xbf").startswith(b"WEBVTT"):
        return raw
    lines = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
    first = next((n for n, line in enumerate(lines) if b"-->" in line), None)
    if first is None:
        return b"WEBVTT\n"
    if first and lines[first - 1].strip():
        first -= 1  # the cue's own identifier line
    return b"WEBVTT\n\n" + b"\n".join(lines[first:])


def _cue_lines(text: str) -> list[str]:
    """The cue's lines as plain words, without the lines that hold nothing."""
    cleaned = (" ".join(clean_html(line).translate(_NO_WIDTH).split()) for line in text.split("\n"))
    return [line for line in cleaned if line]


def _timed_segments(cues: list[Any]) -> list[tuple[float, float, str, None]]:
    """One segment per cue that shows a new line, written without the lines that the cue before it still shows.

    Automatic captions scroll: each cue repeats the last line of the cue before it. A styled uploader track shows each cue
    twice. Both give the same result: a cue loses its leading lines that equal the trailing lines of the cue before it, and
    a cue with none left is dropped. A cue that starts after the one before has ended follows a silence, so the screen was
    clear: a refrain sung again then stays.
    """
    kept: list[tuple[float, float, str, None]] = []
    shown: list[str] = []
    shown_until = 0.0
    for cue in cues:
        start, end, lines = cue.start / _CUE_CLOCK_HZ, cue.end / _CUE_CLOCK_HZ, _cue_lines(cue.text)
        if not lines:
            continue
        held = 0
        if start <= shown_until:
            held = next((n for n in range(min(len(shown), len(lines)), 0, -1) if shown[-n:] == lines[:n]), 0)
        shown, shown_until = lines, end
        if lines[held:]:
            kept.append((start, end, " ".join(lines[held:]), None))
    return kept


def transcript_from_bytes(raw: bytes, *, max_chars: int | None) -> tuple[str | None, str | None]:
    """The timed lines of a WebVTT track, or why there are none. `max_chars` None allows any length."""
    cues = [b for b in webvtt.parse_fragment(_from_first_cue(raw)) if isinstance(b, webvtt.CueBlock)]
    lines = semantic_segments.render_timed_lines(_timed_segments(cues))
    if not lines:
        return None, "the caption track holds no text"
    if max_chars is not None and len(lines) > max_chars:
        return None, (f"the captions have {len(lines):,} characters, and at most {max_chars:,} can be saved with a file; "
                      "the service transcribes the recording itself")
    return lines, None


def transcript_from_file(subtitle_path: Path | None, *, max_chars: int | None) -> tuple[str | None, str | None]:
    if subtitle_path is None or not subtitle_path.is_file():
        return None, "the post has no publisher captions in WebVTT"
    return transcript_from_bytes(subtitle_path.read_bytes(), max_chars=max_chars)


def published_date(raw: dict[str, Any], notes: list[str]) -> str | None:
    """The post's publish date as YYYY-MM-DD, from its `upload_date` or its `timestamp`."""
    published = None
    if isinstance(raw.get("upload_date"), str) and len(raw["upload_date"]) == 8:
        with contextlib.suppress(ValueError):
            published = dt.datetime.strptime(raw["upload_date"], "%Y%m%d").date().isoformat()
    if published is None and isinstance(raw.get("timestamp"), int | float):
        if (posted := moment(raw["timestamp"])) is not None:
            published = posted.date().isoformat()
        else:  # a hostile or garbage time (nan, 1e30) is no date
            notes.append("the post's publish time is not a valid date and was left out")
    return published


def link_record(
    raw: dict[str, Any], key: str, provider_id: str, page_url: str, notes: list[str]
) -> dict[str, str]:
    # Imported here so the child, which needs only the helpers above, does not load the vault code behind the record.
    from . import guards
    from . import link_record as record_module

    record = {
        "provider": key,
        "provider_id": provider_id,
        "url": page_url,
        "published": published_date(raw, notes),
        "uploader": line(raw.get("uploader") or raw.get("channel")),
        "title": line(raw.get("title")),
    }
    description = raw.get("description")
    if isinstance(description, str) and description.strip():
        if len(description.encode("utf-8")) <= guards.MAX_TEXT_CONTENT_BYTES:
            record["description"] = description
        else:
            notes.append("the post description is over the service's text limit and was left out")
    return record_module.validate({k: v for k, v in record.items() if v})

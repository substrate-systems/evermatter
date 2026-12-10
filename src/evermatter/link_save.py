"""`evermatter save <link>`: fetch the media behind a link on this device and keep it as a Source.

The device resolves and downloads with yt-dlp, using the person's own browser login when asked. The service
receives the file through a held upload, the link record and the caption transcript, and never a cookie or a
signed media address. Every failure reduces to a closed code that names what to change; no resolver message is
printed, logged or stored, because those messages can embed signed addresses.

This module needs the optional extra `evermatter[link]` (yt-dlp and PyAV); `__main__` names the install when it is absent.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import datetime as dt
import hashlib
import io
import os
import shutil
import threading
import time
import types
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import av
import yt_dlp
from fastmcp import Client
from yt_dlp import webvtt
from yt_dlp.cookies import SUPPORTED_BROWSERS
from yt_dlp.extractor import gen_extractor_classes
from yt_dlp.utils import DownloadCancelled, clean_html

from . import (
    cli_sign_in,
    client_artifacts,
    client_config,
    document_forms,
    guards,
    link_providers,
    link_record,
    private_json,
    semantic_segments,
    upload_sessions,
)
from .state_paths import state_store_root

RESOLVE_TIMEOUT_SECONDS = 60
#: A download below this rate, after the grace period, is aborted like the service's own pull rule.
MIN_BYTES_PER_SECOND = 256 * 1024
GRACE_SECONDS = 30
#: An estimate from bitrate times duration is rounded up by this factor before it is compared with the cap.
SIZE_MARGIN = 1.2
_MAX_FOLLOWED_RESULTS = 3
#: yt-dlp's WebVTT parser reports cue times on the 90 kHz MPEG clock.
_CUE_CLOCK_HZ = 90_000
#: A resumable upload session expires this long after its last accepted part, so a saved ticket older than this is
#: not tried; a fresh one replaces it.
_TICKET_MAX_AGE_SECONDS = upload_sessions.TTL_SECONDS
#: A saved handle is reused only with this much of its hold left, so the save has time to redeem it.
_HOLD_MARGIN_SECONDS = 120
#: The file in a link's cache folder that says a browser login fetched its bytes.
_LOGIN_MARKER = "fetched-with-login"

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
    "TOO_LARGE": "the file is over the service's upload limit; raise EVERMATTER_UPLOAD_SESSION_MAX_BYTES on the service, or skip this post",
    "DOWNLOAD_TOO_SLOW": "the download stayed under 256 KiB/s; run the command again to resume it",
    "DOWNLOAD_FAILED": "the download failed; run the command again to resume it",
    "UPLOAD_FAILED": "the file did not reach the service; run the command again to resume the upload",
    "SERVICE_UNREACHABLE": "the service could not be reached; check --service and run the command again",
    "SIGN_IN_FAILED": "sign-in to the service did not finish; run the command again and approve it in the browser",
}


class LinkSaveError(Exception):
    """A closed outcome: `code` names the failure and the message names what to change."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or _FIXES[code])
        self.code = code
        self.message = message or _FIXES[code]


class _Abort(DownloadCancelled):
    """Raised inside a progress hook to stop a download with a closed code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Silent:
    """yt-dlp's logger, with nothing kept: its messages can hold signed addresses and cookie paths."""

    def debug(self, _message: str) -> None: ...
    def info(self, _message: str) -> None: ...
    def warning(self, _message: str) -> None: ...
    def error(self, _message: str) -> None: ...


@dataclass(slots=True)
class Outcome:
    """What a run did: the first output line, then diagnostics."""

    summary: str
    diagnostics: list[str]
    ok: bool = True


# --- Policy and the canonical address -------------------------------------------------------------


def find_extractor(url: str) -> Any | None:
    """The resolver's own URL match, with no network: the first suitable extractor that is not the catch-all."""
    for extractor in gen_extractor_classes():
        # `Generic` accepts every URL and fetches the page, so it is never a provider match.
        if extractor.ie_key() != "Generic" and extractor.suitable(url):
            return extractor
    return None


def _valid_link(link: str) -> str:
    try:
        parts = urlsplit(link)
        hostname = parts.hostname
    except ValueError:  # a malformed address, such as an unclosed IPv6 bracket
        raise LinkSaveError("LINK_INVALID") from None
    if (
        parts.scheme not in ("http", "https")
        or not hostname
        or any(c.isspace() or ord(c) < 32 for c in link)
    ):
        raise LinkSaveError("LINK_INVALID")
    return link


def _browser_option(browser: str | None) -> tuple[str, str | None, None, None] | None:
    if not browser:
        return None
    name, _, profile = browser.partition(":")
    if name.lower() not in SUPPORTED_BROWSERS:
        raise LinkSaveError("BROWSER_UNSUPPORTED")
    return (name.lower(), profile or None, None, None)


# --- Resolve ----------------------------------------------------------------------------------------


def _new_downloader(options: dict[str, Any], cookies: tuple | None) -> yt_dlp.YoutubeDL:
    params = {
        "logger": _Silent(),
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
    ydl = yt_dlp.YoutubeDL(params)
    if cookies is not None:
        try:
            # yt-dlp reads the browser's cookie store lazily, on the first request; read it now so a missing,
            # locked or encrypted store is reported as such, not as an unreadable page.
            ydl.cookiejar  # noqa: B018
        except Exception as error:  # noqa: BLE001 - each browser's store fails with its own error types
            raise LinkSaveError("COOKIES_UNREADABLE") from error
    return ydl


def _resolve(url: str, extractor_key: str, cookies: tuple | None) -> dict[str, Any]:
    """The unprocessed result of the link's own extractor. A result from any other extractor is refused."""
    ydl = _new_downloader({}, cookies)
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


def _run_with_timeout(work: Callable[[], Any], seconds: int) -> Any:
    """Run blocking resolver work with a hard time limit; a daemon thread cannot hold the process open."""
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = work()
        except BaseException as error:  # noqa: BLE001 - carried to the caller, which maps it to a closed code
            box["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise LinkSaveError("RESOLVE_TIMEOUT")
    if "error" in box:
        raise box["error"]
    return box["value"]


# --- Format choice and download ---------------------------------------------------------------------


def _estimate_bytes(fmt: dict[str, Any], duration: float | None) -> float | None:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if size:
        return float(size)
    if fmt.get("tbr") and duration:
        return float(fmt["tbr"]) * 1000 / 8 * float(duration)
    return None


def _selector(cap: int, duration: float | None, refusal: dict[str, str]):
    """A yt-dlp format callable: the best single format that carries audio and fits the cap, with no merge.

    A post that has video must give one file with both: its audio stream alone would be saved as if it were the post.
    """

    def select(context: dict[str, Any]):
        formats = context["formats"]
        has_video = any(f.get("vcodec") != "none" for f in formats)
        single = [
            f
            for f in formats
            if f.get("acodec") != "none" and (f.get("vcodec") != "none" or not has_video)
        ]
        if not single:
            refusal["code"] = "NO_SINGLE_FILE_FORMAT"
            return
        fitting = [
            f
            for f in single
            if (e := _estimate_bytes(f, duration)) is None or e * SIZE_MARGIN <= cap
        ]
        if not fitting:
            refusal["code"] = "TOO_LARGE"
            return
        yield fitting[-1]  # yt-dlp sorts worst to best

    return select


class _Pace:
    """The progress hook: it counts bytes against the cap and the rate, and aborts with a closed code."""

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.first: tuple[float, int] | None = None

    def __call__(self, event: dict[str, Any]) -> None:
        if event.get("status") != "downloading":
            return
        done = int(event.get("downloaded_bytes") or 0)
        if done > self.cap:
            raise _Abort("TOO_LARGE")
        now = time.monotonic()
        if self.first is None:
            self.first = (now, done)
        elapsed = now - self.first[0]
        if elapsed > GRACE_SECONDS and (done - self.first[1]) / elapsed < MIN_BYTES_PER_SECOND:
            raise _Abort("DOWNLOAD_TOO_SLOW")


def _caption_language(info: dict[str, Any]) -> str | None:
    """The first publisher caption track in WebVTT. Automatic captions are never read."""
    for language, tracks in (info.get("subtitles") or {}).items():
        # `live_chat` is yt-dlp's own token for a stream's chat replay, which is not a caption track.
        if language != "live_chat" and any(track.get("ext") == "vtt" for track in tracks or ()):
            return language
    return None


def _download(
    raw: dict[str, Any], directory: Path, cap: int, cookies: tuple | None
) -> tuple[dict[str, Any], str | None]:
    """Download the chosen format into `directory`. Returns the result and the caption language it requested."""
    if not raw.get("formats") and not raw.get("url"):
        raise LinkSaveError("NO_MEDIA")
    refusal: dict[str, str] = {}
    language = _caption_language(raw)
    options: dict[str, Any] = {
        "outtmpl": str(directory / "media.%(ext)s"),
        "continuedl": True,
        "overwrites": False,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "format": _selector(cap, raw.get("duration"), refusal),
        "progress_hooks": [_Pace(cap)],
        **(
            {"writesubtitles": True, "subtitleslangs": [language], "subtitlesformat": "vtt"}
            if language
            else {}
        ),
    }
    ydl = _new_downloader(options, cookies)
    try:
        result = ydl.process_ie_result(copy.deepcopy(raw), download=True)
    except _Abort as stopped:
        if stopped.code == "TOO_LARGE":
            for partial in directory.glob("media.*"):
                partial.unlink(missing_ok=True)
        raise LinkSaveError(stopped.code) from stopped
    except yt_dlp.utils.YoutubeDLError as error:
        raise LinkSaveError(refusal.get("code", "DOWNLOAD_FAILED")) from error
    if refusal:
        raise LinkSaveError(refusal["code"])
    return result, language


# --- Container, transcript, record ---------------------------------------------------------------------


def _is_transport_stream(path: Path) -> bool:
    """MPEG transport stream packets are 188 bytes and each starts with the sync byte 0x47."""
    with path.open("rb") as stream:
        head = stream.read(188 * 3 + 1)
    return len(head) > 188 * 2 and head[0] == head[188] == head[376] == 0x47


def _remux_to_mp4(source: Path, target: Path) -> None:
    """Copy every audio and video stream into MP4 without re-encoding."""
    with av.open(str(source)) as incoming, av.open(str(target), "w", format="mp4") as outgoing:
        mapping = {}
        for stream in incoming.streams:
            if stream.type in ("video", "audio"):
                # PyAV renamed this call in 14; the extra allows both ranges.
                add = getattr(outgoing, "add_stream_from_template", None)
                mapping[stream.index] = add(stream) if add else outgoing.add_stream(template=stream)
        for packet in incoming.demux(*[s for s in incoming.streams if s.index in mapping]):
            if packet.dts is not None:
                packet.stream = mapping[packet.stream.index]
                outgoing.mux(packet)


def _settle_container(downloaded: Path, directory: Path, name: str) -> tuple[Path, str, str]:
    """The file to send, its upload name and its type. A transport stream is remuxed; if that fails it keeps its true type."""
    if not _is_transport_stream(downloaded):
        return downloaded, f"{name}{downloaded.suffix}", _mime(downloaded.suffix)
    target = directory / "media.remuxed.mp4"
    try:
        _remux_to_mp4(downloaded, target)
        if target.stat().st_size > 0:
            return target, f"{name}.mp4", "video/mp4"
    except Exception:  # noqa: BLE001 - PyAV raises many types; any failure falls back to the true type
        pass
    target.unlink(missing_ok=True)
    return downloaded, f"{name}.ts", "video/mp2t"


def _mime(suffix: str) -> str:
    import mimetypes

    return mimetypes.types_map.get(suffix.lower(), "application/octet-stream")


def _transcript(subtitle_path: Path | None) -> tuple[str | None, str | None]:
    """The timed lines of a WebVTT track, or why there are none."""
    if subtitle_path is None or not subtitle_path.is_file():
        return None, "the post has no publisher captions in WebVTT"
    cues = [
        b
        for b in webvtt.parse_fragment(subtitle_path.read_bytes())
        if isinstance(b, webvtt.CueBlock)
    ]
    lines = semantic_segments.render_timed_lines(semantic_segments.without_held_lines([
        (cue.start / _CUE_CLOCK_HZ, cue.end / _CUE_CLOCK_HZ, " ".join(clean_html(cue.text).split()), None)
        for cue in cues
    ]))
    if not lines:
        return None, "the caption track holds no text"
    if len(lines) > client_artifacts.MAX_TRANSCRIPTION_CHARS:
        return (
            None,
            f"the captions are over {client_artifacts.MAX_TRANSCRIPTION_CHARS:,} characters",
        )
    return lines, None


def _line(value: object) -> str | None:
    """One short printable line, or None: the service refuses anything else in a single-line key."""
    if not isinstance(value, str):
        return None
    text = "".join(c if c.isprintable() else " " for c in value)
    return " ".join(text.split())[:512] or None


def _link_record(
    raw: dict[str, Any], key: str, provider_id: str, page_url: str, notes: list[str]
) -> dict[str, str]:
    published = None
    if isinstance(raw.get("upload_date"), str) and len(raw["upload_date"]) == 8:
        with contextlib.suppress(ValueError):
            published = dt.datetime.strptime(raw["upload_date"], "%Y%m%d").date().isoformat()
    if published is None and isinstance(raw.get("timestamp"), int | float):
        try:
            published = dt.datetime.fromtimestamp(raw["timestamp"], dt.UTC).date().isoformat()
        except (
            ValueError,
            OverflowError,
            OSError,
        ):  # a hostile or garbage time (nan, 1e30) is no date
            notes.append("the post's publish time is not a valid date and was left out")
    record = {
        "provider": key,
        "provider_id": provider_id,
        "url": page_url,
        "published": published,
        "uploader": _line(raw.get("uploader") or raw.get("channel")),
        "title": _line(raw.get("title")),
    }
    description = raw.get("description")
    if isinstance(description, str) and description.strip():
        if len(description.encode("utf-8")) <= guards.MAX_TEXT_CONTENT_BYTES:
            record["description"] = description
        else:
            notes.append("the post description is over the service's text limit and was left out")
    return link_record.validate({k: v for k, v in record.items() if v})


# --- The run ------------------------------------------------------------------------------------------------


def _cache_path(canonical: str) -> Path:
    return state_store_root() / "link-save" / hashlib.sha256(canonical.encode()).hexdigest()[:20]


def _cache_directory(canonical: str) -> Path:
    """One private folder per link: downloads, the upload ticket and the held handle live here until the save is confirmed."""
    directory = _cache_path(canonical)
    directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.parent.chmod(0o700)
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    return directory


def _discard_cache(canonical: str) -> None:
    """Delete an earlier run's cached download, ticket and handle for this link."""
    shutil.rmtree(_cache_path(canonical), ignore_errors=True)


def _body(result: Any) -> dict[str, Any]:
    """A tool reply's structured body, with the `result` wrapper some tools add removed."""
    body = result.structured_content
    if isinstance(body, dict) and set(body) == {"result"} and isinstance(body["result"], dict):
        body = body["result"]
    return body if isinstance(body, dict) else {}


async def _call(client: Client, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments, raise_on_error=False)
    body = _body(result)
    if result.is_error:
        text = " ".join(getattr(block, "text", "") for block in result.content)
        raise LinkSaveError("SAVE_REFUSED", f"the service refused {tool}: {text[:400]}")
    return body


def _title_for(url: str) -> str:
    parts = urlsplit(url)
    return _line(f"Link {parts.hostname}{parts.path}".rstrip("/")) or "Saved link"


async def run(
    link: str,
    *,
    note: str = "",
    browser: str | None = None,
    service: str | None = None,
    client_factory: Callable[[str], Client] | None = None,
    upload_transport=None,
) -> Outcome:
    """Save one link. `client_factory` and `upload_transport` let a test reach an in-process service."""
    link = _valid_link(link)
    cookies = _browser_option(browser)
    extractor = find_extractor(link)
    key = extractor.ie_key() if extractor else None
    keeps_original = link_providers.keeps(key) == "original"
    provider_id = extractor.get_temp_id(link) if extractor else None
    canonical = (link_providers.canonical_url(key, provider_id) if keeps_original else None) or link

    try:
        # The same canonical address that sign-in and sign-out key the token by, so all three reach one endpoint.
        mcp_url = client_config.normalize_mcp_url(service or cli_sign_in.registered_service_url())
    except ValueError as error:
        raise LinkSaveError(
            "SERVICE_UNREACHABLE", f"--service is not a usable address: {error}"
        ) from None
    factory = client_factory or (lambda url: Client(url, auth=cli_sign_in.oauth(url), timeout=120))
    async with factory(mcp_url) as client:
        found = await _call(
            client,
            "inspect_memory",
            {"operation": "sources.by_url", "arguments": {"url": canonical}},
        )
        notes: list[str] = []
        if found.get("state") == "found":
            # Only a Source that holds the content stops the download; a service older than this
            # change sends no `holds_content`, and a missing field keeps the old stop.
            holding = next((s for s in found.get("sources", []) if s.get("holds_content", True)), None)
            if holding is not None:
                _discard_cache(
                    canonical
                )  # an earlier interrupted run's download is not needed any more
                return Outcome(
                    f"Already saved: {holding.get('title') or canonical} is a Source here; nothing was downloaded.",
                    [f"source: {holding.get('path')}", f"address: {found.get('url')}"],
                )
        if found.get("state") == "unknown":
            notes.append("the service could not say whether this link is saved; the save continues")
        if not keeps_original:
            text = f"{link}\n\n{note}".strip()
            saved = await _call(
                client,
                "save_source",
                {
                    "title": _title_for(link),
                    "source_kind": link_providers.source_kind(key),
                    "content": text,
                    "url": link,
                    "document_form": document_forms.CITATION_RECORD,
                    "detail": "full",
                },
            )
            where = ((saved.get("diagnostics") or {}).get("source") or {}).get("path")
            return Outcome(
                "Saved: the link and your note are kept as a text Source; no media was downloaded.",
                [*([f"source: {where}"] if where else []), *notes],
            )
        cap = int(found.get("max_upload_bytes") or upload_sessions.max_bytes_from_env())
        return await _save_original(
            client, link, key, provider_id, canonical, note, cookies, cap, notes, upload_transport
        )


async def _save_original(
    client, link, key, provider_id, canonical, note, cookies, cap, notes, upload_transport
) -> Outcome:
    directory = _cache_directory(canonical)
    previous_umask = os.umask(0o077)  # every file yt-dlp, PyAV and this module write is 0600
    try:
        handle = private_json.read_object(directory / "handle.json")
        if (
            handle is None
            or not _still_held(handle)
            or private_json.read_object(directory / "record.json") is None
        ):
            try:
                raw = await asyncio.to_thread(
                    _run_with_timeout, lambda: _resolve(link, key, cookies), RESOLVE_TIMEOUT_SECONDS
                )
            except LinkSaveError:
                raise
            except Exception:  # noqa: BLE001 - extractors raise many types and their messages can embed signed addresses
                raise LinkSaveError("RESOLVE_FAILED") from None
            if cookies is not None:
                # Written before the download, so a later run that reuses these bytes knows a login fetched them,
                # whatever happened to record.json. The marker goes with the cache folder.
                (directory / _LOGIN_MARKER).touch()
            downloaded, language = await asyncio.to_thread(_download, raw, directory, cap, cookies)
            media = Path(downloaded["requested_downloads"][0]["filepath"])
            subtitle = (
                (downloaded.get("requested_subtitles") or {})
                .get(language or "", {})
                .get("filepath")
            )
            send_path, send_name, mime = _settle_container(
                media, directory, f"{provider_id or 'link'}"
            )
            size = send_path.stat().st_size
            if size > cap:
                raise LinkSaveError("TOO_LARGE")
            sha256 = _digest(send_path)
            meta = {
                "title": downloaded.get("title"),
                "source_kind": link_providers.source_kind(key),
                # Any run that fetched these cached bytes with a login protects the Source that keeps them.
                "used_login": (directory / _LOGIN_MARKER).exists(),
                "record": _link_record(
                    raw, key, provider_id or str(raw.get("id")), canonical, notes
                ),
                "sha256": sha256,
                "size": size,
                "name": send_name,
                "mime": mime,
            }
            text, why = _transcript(Path(subtitle) if subtitle else None)
            meta["transcript"], meta["transcript_note"] = text, why
            private_json.write_object(directory / "record.json", meta)
            handle = await _upload(client, directory, send_path, meta, upload_transport)
        meta = private_json.read_object(directory / "record.json") or {}
        return await _save_held(
            client, directory, canonical, handle, meta, note, cookies is not None, notes
        )
    finally:
        os.umask(previous_umask)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def _upload(
    client, directory: Path, path: Path, meta: dict[str, Any], upload_transport
) -> dict[str, Any]:
    """Send the file through a held ticket and return the held handle. A saved ticket is tried first so an interrupted upload resumes."""
    from . import __main__ as cli

    ticket_path = directory / "ticket.json"
    saved = private_json.read_object(ticket_path)
    fresh_enough = (
        saved is not None
        and saved.get("sha256") == meta["sha256"]
        and time.time() - saved.get("issued", 0) < _TICKET_MAX_AGE_SECONDS
    )
    for attempt in ((saved["descriptor"],) if fresh_enough else ()) + (None,):
        if attempt is None:
            descriptor = await _call(
                client,
                "upload_files",
                {
                    "lane": "source",
                    "hold": True,
                    "expected_sha256": meta["sha256"],
                    "size_bytes": meta["size"],
                },
            )
            private_json.write_object(
                ticket_path,
                {"descriptor": descriptor, "sha256": meta["sha256"], "issued": time.time()},
            )
        else:
            descriptor = attempt
        descriptor_file = directory / "handoff.json"
        private_json.write_object(descriptor_file, descriptor)
        arguments = types.SimpleNamespace(
            handoff_file=str(descriptor_file),
            file=path.name,
            root=str(directory),
            filename=meta["name"],
            lane=None,
        )
        received: list[dict[str, Any]] = []
        with contextlib.ExitStack() as quiet:
            if attempt is not None:
                # A saved ticket may be spent; its refusal is not shown, the fresh ticket's is.
                quiet.enter_context(contextlib.redirect_stderr(io.StringIO()))
            code = await asyncio.to_thread(
                cli._attach_handoff,
                arguments,
                transport=upload_transport,
                on_receipt=received.append,
            )
        descriptor_file.unlink(missing_ok=True)
        if code == 0 and received:
            held = received[0]
            if attempt is not None and not _still_held(held):
                # The saved ticket replayed the receipt of a hold that has since expired: send on a fresh ticket.
                # A fresh receipt is trusted as issued, so a skewed device clock cannot refuse it.
                ticket_path.unlink(missing_ok=True)
                continue
            private_json.write_object(directory / "handle.json", held)
            return held
        # A failed transfer keeps the saved ticket, so the next run resumes from the acknowledged offset.
    raise LinkSaveError("UPLOAD_FAILED")


def _still_held(handle: dict[str, Any]) -> bool:
    """Whether the service still holds a saved handle, by the expiry its receipt names, with time left to redeem it."""
    try:
        expires = dt.datetime.fromisoformat(
            str(handle["expires_at"]).replace("Z", "+00:00")
        ).timestamp()
    except (KeyError, ValueError):
        return False
    return time.time() < expires - _HOLD_MARGIN_SECONDS


async def _save_held(
    client,
    directory: Path,
    canonical: str,
    handle: dict[str, Any],
    meta: dict[str, Any],
    note: str,
    login: bool,
    notes: list[str],
) -> Outcome:
    file = handle["file"]
    record = dict(meta["record"])
    # A login used by this run or by the run that downloaded the file protects the Source and its original.
    protect = login or bool(meta.get("used_login")) or (directory / _LOGIN_MARKER).exists()
    options: dict[str, Any] = {"link": record}
    if meta.get("transcript"):
        options["transcriptions"] = [{"file_id": file["file_id"], "text": meta["transcript"]}]
    if protect:
        options["raw_protection"] = True
    arguments: dict[str, Any] = {
        "title": meta.get("title")
        or record.get("title")
        or f"{record['provider']} {record['provider_id']}",
        "source_kind": meta["source_kind"],
        "files": [file],
        "detail": "full",
        "options": options,
    }
    if note.strip():
        # The person's own words get their own section, apart from the post's description.
        arguments["why"] = note.strip()
    try:
        saved = await _call(client, "save_source", arguments)
    except LinkSaveError:
        # The next run asks the saved ticket again: a live hold is replayed, an expired one is sent afresh.
        (directory / "handle.json").unlink(missing_ok=True)
        raise
    stored = (saved.get("files") or [{}])[0]
    if stored.get("outcome") not in ("stored", "replayed") or stored.get("hash") != meta["sha256"]:
        (directory / "handle.json").unlink(missing_ok=True)
        raise LinkSaveError(
            "SAVE_REFUSED", "the service did not confirm the stored file; run the command again"
        )
    _discard_cache(canonical)
    if stored.get("state") == "already_stored":
        # The service kept the earlier copy and wrote nothing new: this address, note and record went nowhere.
        return Outcome(
            f"Already saved: the same media is kept as {stored.get('page')}; "
            "this address, your note and its link record were not added.",
            [f"source: {stored.get('page')}", *notes],
        )
    transcript = (
        "its transcript"
        if meta.get("transcript")
        else "a transcript that follows when transcription finishes"
    )
    diagnostics = [
        f"source: {stored.get('page')}",
        f"size: {meta['size']:,} bytes",
        f"raw protected: {'yes' if protect else 'no'}",
    ]
    if meta.get("transcript_note"):
        diagnostics.append(f"captions: {meta['transcript_note']}")
    return Outcome(
        f"Saved: {record.get('title') or record['provider_id']} is kept with its original, its link and {transcript}.",
        [*diagnostics, *notes],
    )
